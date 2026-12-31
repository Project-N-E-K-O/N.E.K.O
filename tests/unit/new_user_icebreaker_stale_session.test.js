'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const FREE_TEXT_RUNTIME_PATH = path.resolve(__dirname, '../../static/tutorial/icebreaker/free-text-runtime.js');
const ICEBREAKER_PATH = path.resolve(__dirname, '../../static/tutorial/icebreaker/new-user-icebreaker.js');

function loadIcebreaker({ fetchImpl, setup, random, now }) {
  const listeners = new Map();
  const storage = new Map();
  const clearPromptCalls = [];
  const setPromptCalls = [];
  const dispatchedEvents = [];
  const openWindowCalls = [];

  const chatHost = {
    openWindow(opts) { openWindowCalls.push(opts); },
    isMounted: () => true,
    appendMessage: async (msg) => msg || true,
    setIcebreakerChoicePrompt(payload) { setPromptCalls.push(payload); },
    clearIcebreakerChoicePrompt(sessionId) { clearPromptCalls.push(sessionId); },
  };

  const windowObj = {
    location: { pathname: '/' },
    document: {
      visibilityState: 'visible',
      getElementById: () => null,
      querySelector: () => null,
      addEventListener() {},
      removeEventListener() {},
    },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    lanlan_config: { lanlan_name: 'Neko' },
    reactChatWindowHost: chatHost,
    nekoLocalMutationSecurity: {
      getMutationHeaders: async () => ({ 'Content-Type': 'application/json', 'X-CSRF-Token': 'tok-1' }),
      refreshToken: async () => {},
    },
    CustomEvent: class {
      constructor(type, init) {
        this.type = type;
        this.detail = init && init.detail;
        this.cancelable = init?.cancelable === true;
        this.defaultPrevented = false;
      }
      preventDefault() {
        if (this.cancelable) this.defaultPrevented = true;
      }
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener() {},
    dispatchEvent(evt) {
      dispatchedEvents.push(evt);
      for (const fn of listeners.get(evt.type) || []) fn(evt);
      return !evt.defaultPrevented;
    },
    setTimeout(fn, delay) {
      if (delay < 10000) return global.setTimeout(fn, 0);
      return 1;
    },
    clearTimeout() {},
  };

  const context = {
    AbortController,
    window: windowObj,
    document: windowObj.document,
    CustomEvent: windowObj.CustomEvent,
    fetch: fetchImpl,
    console: { log() {}, warn() {}, error() {} },
    setTimeout: windowObj.setTimeout,
    clearTimeout: windowObj.clearTimeout,
    Promise,
    Date: now ? class extends Date { static now() { return now(); } } : Date,
    Math: random ? Object.assign(Object.create(Math), { random }) : Math,
    JSON,
    Object,
    Array,
    String,
    Number,
    Error,
  };
  windowObj.window = windowObj;
  setup?.(windowObj);

  vm.createContext(context);
  vm.runInContext(fs.readFileSync(FREE_TEXT_RUNTIME_PATH, 'utf8'), context, { filename: FREE_TEXT_RUNTIME_PATH });
  vm.runInContext(fs.readFileSync(ICEBREAKER_PATH, 'utf8'), context, { filename: ICEBREAKER_PATH });
  return { windowObj, listeners, clearPromptCalls, setPromptCalls, dispatchedEvents, openWindowCalls };
}

async function waitFor(predicate, timeoutMs = 1000) {
  const deadline = Date.now() + timeoutMs;
  while (!predicate()) {
    if (Date.now() >= deadline) return false;
    await new Promise((r) => setTimeout(r, 5));
  }
  return true;
}

// Match the manager's three notifications for one completion. The first
// carries the saved state, the two later ones share the live object.
async function trayScenario({ change, onLocale, onRoute, source = 'auto', openedAfter = 500, waitMs = 121000 } = {}) {
  let now = 1800000000000;
  let open = true;
  let observed = false;
  const calls = [];
  const endState = { ended: true, outcome: 'complete', day: 1, endedAt: now, source };
  const { windowObj: page, setPromptCalls } = loadIcebreaker({
    now: () => now,
    setup(win) {
      win.appState = {};
      win.document.body = { classList: { contains(name) {
        if (name !== 'neko-day1-systray-intro-open') return false;
        observed = true;
        return open;
      } } };
    },
    fetchImpl: async url => {
      const reply = data => ({ ok: true, json: async () => data });
      if (url.endsWith('icebreaker_scripts.json')) return reply(require('../../static/tutorial/icebreaker/icebreaker_scripts.json'));
      if (url.includes('/locales/')) {
        onLocale?.(page);
        return reply(require('../../static/tutorial/icebreaker/locales/zh-CN.json'));
      }
      calls.push(url);
      if (url.endsWith('/route/start')) onRoute?.(page);
      return reply({ ok: true });
    },
  });
  const emit = (type, detail) => page.dispatchEvent(new page.CustomEvent(type, { detail }));
  emit('neko:avatar-floating-guide-complete', { endState: { ...endState, source: 'avatar_floating_guide_state' } });
  page.avatarFloatingGuideEndState = endState;
  emit('neko:avatar-floating-guide-complete', { endState });
  emit('neko:tutorial-completed', { page: 'home', endState });
  const detail = { source: 'day1_systray_intro', endState, openedAt: now + openedAfter };
  now += openedAfter;
  assert.ok(await waitFor(() => observed));
  assert.deepEqual(calls, [], 'the modal still owns input');
  now += waitMs;
  change?.(page, detail, emit, now);
  open = false;
  emit('neko:day1-systray-intro-closed', detail);
  assert.ok(await waitFor(() => setPromptCalls.length || !page.NekoNewUserIcebreakerState.isPeriodActive()));
  return { calls, prompts: setPromptCalls, page };
}

test('a long tray introduction pauses the live first-day deadline exactly once', async () => {
  for (const waitMs of [30000, 121000, 600000]) {
    const { calls, prompts } = await trayScenario({ waitMs });
    assert.equal(prompts.length, 1);
    assert.equal(calls.filter(url => url.endsWith('/route/start')).length, 1);
    assert.equal(calls.filter(url => url.endsWith('/speak')).length, 1);
  }
});

test('a full restart still offers the first meeting after a long tray introduction', async () => {
  const { calls, prompts } = await trayScenario({ source: 'manual_reset', waitMs: 180000 });
  assert.equal(prompts.length, 1);
  assert.equal(calls.filter(url => url.endsWith('/route/start')).length, 1);
});

test('the tray cannot renew stale, replayed or superseded first-day prompts', async () => {
  for (const [reason, options] of Object.entries({
    replay: { source: 'manual' },
    supersededRestart: { source: 'manual_reset', change: (_, detail, emit) => emit('neko:tutorial-started') },
    expiredBeforeOpen: { openedAfter: 121000 },
    copiedState: { change: (_, detail) => { detail.endState = { ...detail.endState }; } },
    newerGuide: { change: page => { page.avatarFloatingGuideEndState = { ...page.avatarFloatingGuideEndState }; } },
    role: { change: page => { page.lanlan_config.lanlan_name = 'Other'; } },
    switchedBack: { change: page => { page.appState._switchAttemptCounter = 2; } },
    voiceCall: { change: page => { page.appState.isRecording = true; } },
    freshGuide: { change: (_, detail, emit) => emit('neko:tutorial-started') },
    whileLoading: { onLocale: page => { page.lanlan_config.lanlan_name = 'Other'; } },
    text: { change: (page, _, emit, now) => { page.lastUserInputTime = now; } },
    speech: { change: (page, _, emit, now) => { page.appState.userRecentSpeechTime = now; } },
    desktop: { change: (_, detail, emit) => emit('neko:cross-window-user-activity', { kind: 'conversation' }) },
    pagehide: { change: (_, detail, emit) => emit('pagehide') },
    reset: { change: (_, detail, emit) => emit('neko:new-user-icebreaker-reset') },
    started: { change: page => page.localStorage.setItem('neko.new_user_icebreaker.v1',
      JSON.stringify({ days: { 1: { started: true, completed: false } } })) },
  })) {
    const { calls, prompts } = await trayScenario(options);
    assert.deepEqual(calls, [], reason);
    assert.deepEqual(prompts, [], reason);
  }
});

test('a role change while the tray handoff is opening releases the route without a first line', async () => {
  const { calls, prompts, page } = await trayScenario({ onRoute: win => { win.lanlan_config.lanlan_name = 'Other'; } });
  assert.deepEqual(calls, ['/api/icebreaker/route/start', '/api/icebreaker/route/end']);
  assert.deepEqual(prompts, []);
  assert.equal(page.newUserIcebreaker.getActiveSession(), null);
});

// Real node graph, no server, device, personal profile or live renderer.
async function seatFixture({ desktop = false, restore, decision, onPost, perform, random, ready = true, reduced = false } = {}) {
  const calls = [], performances = [], sent = [];
  const { windowObj: page, setPromptCalls } = loadIcebreaker({
    random,
    setup(win) {
      win.__NEKO_MULTI_WINDOW__ = !!(desktop || restore);
      win.nekoElectronIcebreakerBridge = { send(message) { sent.push(message); } };
      win.matchMedia = () => ({ matches: reduced });
      win.NekoFaceBridge = {
        presenceReady: ready,
        playIcebreakerReaction(...args) {
          performances.push(args);
          return perform?.();
        },
      };
      if (restore) {
        win.__NEKO_MANAGED_WINDOW_REBUILD__ = true;
        win.localStorage.setItem('neko.new_user_icebreaker.v1', JSON.stringify({
          version: 1, days: { 1: { nodeId: restore, sessionId: 'prior', lanlanName: 'Neko',
            started: true, completed: false, updatedAt: Date.now() } },
        }));
      }
    },
    fetchImpl: async (url, options) => {
      const reply = data => ({ ok: true, json: async () => data });
      if (url.endsWith('icebreaker_scripts.json')) return reply(require('../../static/tutorial/icebreaker/icebreaker_scripts.json'));
      if (url.includes('/locales/')) return reply(require('../../static/tutorial/icebreaker/locales/zh-CN.json'));
      if (url.includes('/route/state')) return reply({ ok: true, state: { icebreaker_active: false } });
      const route = url.replace('/api/icebreaker/', '');
      const body = JSON.parse(options.body);
      calls.push({ route, body });
      if (route === 'free-text/interpret') return reply({ ok: true, ...(decision || {}) });
      return reply((await onPost?.(route, body)) || { ok: true });
    },
  });
  const session = () => page.newUserIcebreaker.getActiveSession();
  const promptCount = () => page.__NEKO_MULTI_WINDOW__
    ? sent.filter(m => m.action === 'icebreaker_set_choice_prompt').length
    : setPromptCalls.length;
  if (restore) assert.ok(await waitFor(() => promptCount() === 1), 'restore pending prompt');
  else assert.ok(await page.newUserIcebreaker.startFromEndState({
    ended: true, outcome: 'complete', day: 1, endedAt: Date.now(),
  }));
  const send = choice => {
    const detail = { sessionId: session().sessionId };
    if (choice) detail.choice = choice;
    else detail.text = 'An unrelated example, without a choice keyword.';
    page.dispatchEvent(new page.CustomEvent(choice ? 'neko:icebreaker-choice-selected' : 'neko:icebreaker-free-text-submitted', { detail }));
  };
  const settled = async () => assert.ok(await waitFor(() => !session()?.choiceInFlight && !session()?.freeTextInFlight));
  const prompts = () => page.__NEKO_MULTI_WINDOW__
    ? sent.filter(m => m.action === 'icebreaker_set_choice_prompt').map(m => m.prompt)
    : setPromptCalls;
  return { page, performances, calls, sent, session, promptCount, prompts, send, settled };
}

test('the first sofa hint travels with the original delayed choices only, including the desktop relay', async () => {
  for (const desktop of [false, true]) {
    const f = await seatFixture({ desktop });
    const first = f.prompts()[0];
    assert.equal(first.day1SeatHint, 'seat');
    assert.deepEqual(Array.from(first.options, o => o.choice), ['A', 'B']);
    assert.ok(first.revealDelayMs >= 700 && first.revealDelayMs <= 1400);
    f.send('A');
    await f.settled();
    assert.equal(f.prompts()[1].day1SeatHint, undefined);
    await f.page.newUserIcebreaker.start(1);
    assert.equal(f.prompts().at(-1).day1SeatHint, undefined);
  }
});

test('the first sofa hint respects reduced motion and is not repeated on restoration', async () => {
  for (const options of [{ reduced: true }, { ready: false }]) {
    const f = await seatFixture(options);
    assert.equal(f.prompts()[0].day1SeatHint, 'reply');
  }
  const restored = await seatFixture({ restore: '1' });
  assert.equal(restored.prompts()[0].day1SeatHint, undefined);
});

for (const [choice, kind] of [['A', 'invite'], ['B', 'cushion']]) {
  for (const route of ['button', 'free text']) {
    test('day 1 seat: ' + route + ' -> ' + kind + ' after accepted delivery only', async () => {
      const f = await seatFixture({
        desktop: choice === 'B', decision: { action: 'choose', choice },
        perform: () => new Promise(() => {}), // The prompt must not await the optional layer.
      });
      assert.equal(f.performances.length, 0);
      f.send(route === 'button' ? choice : null);
      f.send(choice); // Suppress a duplicate during the in-flight write.
      await f.settled();
      assert.equal(f.promptCount(), 2);
      assert.equal(f.session().nodeId, '1' + choice);
      assert.equal(f.performances.length, 1);
      const args = f.performances[0];
      assert.equal(args.length, 3);
      assert.equal(args[0], kind);
      assert.equal(args[1](), true);
      assert.deepEqual(f.calls.filter(c => c.route === 'choice').map(c => c.body.choice), [choice]);
      assert.equal(f.calls.filter(c => c.route === 'free-text/interpret').length, route === 'button' ? 0 : 1);
      const speech = f.calls.filter(c => c.route === 'speak');
      assert.deepEqual(speech.map(c => c.body.event.voice_key),
        ['icebreaker_day1_1', 'icebreaker_day1_1' + choice]);
      assert.match(args[2], /^icebreaker-tts-\d{13}-[0-9a-z]{6}$/);
      assert.equal(args[2], speech[1].body.request_id);
      assert.notEqual(args[2], speech[0].body.request_id);
      assert(!JSON.stringify([f.sent, f.session(), f.page.NekoNewUserIcebreakerState.readStore()]).includes(args[2]));
      assert.doesNotMatch(JSON.stringify(f.sent), /"invite"|"cushion"/);
      f.send('A');
      await f.settled();
      assert.equal(f.performances.length, 1, 'a deeper node cannot replay the seat');
      assert.equal(args[1](), false, 'the old node no longer owns a gesture');
    });
  }
}

test('day 1 seat: an exact fraction still generates a complete speech request id', async () => {
  const f = await seatFixture({ random: () => .5 });
  f.send('B');
  await f.settled();
  assert.match(f.performances[0][2], /^icebreaker-tts-\d{13}-i00000$/);
});

test('day 1 seat: muted speech still cues before the request and repeating the voice does not replay it', async () => {
  let cueId, firstRequest, release;
  const f = await seatFixture({
    perform() { cueId = f.performances[0][2]; },
    onPost(route, body) {
      if (route !== 'speak' || body.event.voice_key !== 'icebreaker_day1_1A' || firstRequest) return;
      firstRequest = { requestId: body.request_id, cueAtSubmit: cueId };
      return new Promise(resolve => { release = () => resolve({ ok: false, reason: 'tts_disabled' }); });
    },
  });
  f.page.appState = { lanlan_name: 'Neko', disableTts: true };
  f.send('A');
  await f.settled();
  assert.ok(firstRequest?.requestId);
  assert.equal(firstRequest.cueAtSubmit, firstRequest.requestId);
  assert.equal(f.promptCount(), 2, 'speech completion must not hold back the next prompt');
  release();
  await f.page.newUserIcebreaker.speak('Repeated example', 'icebreaker_day1_1A');
  assert.equal(f.performances.length, 1);
  assert.notEqual(f.calls.at(-1).body.request_id, cueId);
});

test('day 1 seat: wait for both choice and assistant append, including a write retry', async () => {
  let acceptChoice, acceptAppend, writes = 0;
  const f = await seatFixture({ onPost(route) {
    if (route !== 'choice') return;
    if (++writes === 1) return { ok: false };
    return new Promise(resolve => { acceptChoice = () => resolve({ ok: true }); });
  } });
  f.page.reactChatWindowHost.appendMessage = msg => msg.role === 'assistant'
    ? new Promise(resolve => { acceptAppend = () => resolve(msg); }) : msg;
  f.send('A');
  assert.ok(await waitFor(() => acceptChoice));
  assert.equal(f.performances.length, 0);
  acceptChoice();
  assert.ok(await waitFor(() => acceptAppend));
  assert.equal(f.performances.length, 0);
  acceptAppend();
  await f.settled();
  assert.equal(f.performances.length, 1);
});

test('day 1 seat: no gesture on a restored root or restored answer, even after the next choice', async () => {
  for (const restore of ['1', '1A', '1B']) {
    const f = await seatFixture({ restore });
    assert.equal(f.session().nodeId, restore);
    f.send('B');
    await f.settled();
    assert.equal(f.session().nodeId, restore + 'B');
    assert.equal(f.performances.length, 0);
  }
});

test('day 1 seat: stale route, failed writes, a rejected append and free-text fallback stay silent', async () => {
  for (const fault of ['stale', 'choice', 'context', 'append', 'fallback', 'role', 'empty', 'reset']) {
    const f = await seatFixture({ decision: { action: 'respond_and_keep_options', reply: 'Try again.' },
      onPost(route, body) {
        if (fault === 'stale' && route === 'choice') return { ok: true, skipped: 'stale_session' };
        if (fault === 'choice' && route === 'choice') return { ok: false };
        if (fault === 'context' && route === 'context' && body.event.node_id === '1A') return { ok: false };
      } });
    if (fault === 'append') f.page.reactChatWindowHost.appendMessage = msg => msg.role === 'assistant' ? null : msg;
    if (fault === 'empty') f.page.lanlan_config.lanlan_name = '';
    f.send(fault === 'fallback' ? null : 'A');
    if (fault === 'role') f.page.lanlan_config.lanlan_name = 'Another';
    if (fault === 'reset') f.page.dispatchEvent(new f.page.CustomEvent('neko:new-user-icebreaker-reset'));
    await f.settled();
    assert.equal(f.performances.length, 0, fault);
    if (fault === 'choice') assert.equal(f.calls.filter(c => c.route === 'choice').length, 2);
    if (fault === 'context') assert.equal(f.session().nodeId, '1A', 'do not change existing chat behavior');
  }
});

test('day 1 seat: release, reset, page exit, replacement and character change revoke live gestures', async () => {
  for (const reason of ['release', 'reset', 'pagehide', 'restart', 'role']) {
    const f = await seatFixture({ decision: { action: 'release', topic_state: 'hard_exit' } });
    f.send('B');
    await f.settled();
    const current = f.performances[0][1];
    assert.ok(current());
    if (reason === 'release') { f.send(null); await f.settled(); }
    else if (reason === 'role') f.page.appState = { lanlan_name: 'Another' };
    else if (reason === 'restart') await f.page.newUserIcebreaker.start('1');
    else f.page.dispatchEvent(new f.page.CustomEvent(reason === 'reset' ? 'neko:new-user-icebreaker-reset' : reason));
    assert.equal(current(), false, reason);
    delete f.page.appState;
    assert.equal(current(), false, 'a revoked gesture cannot resume');
  }
});

test('day 1 seat: absent, throwing or rejecting face bridge does not affect speech or prompts', async () => {
  for (const perform of [null, () => { throw Error('no model'); }, () => Promise.reject(Error('disposed'))]) {
    const f = await seatFixture({ perform });
    if (!perform) delete f.page.NekoFaceBridge;
    f.send('A');
    await f.settled();
    assert.equal(f.promptCount(), 2);
    assert.equal(f.calls.filter(c => c.route === 'speak').length, 2);
  }
});

test('F0489: stale_session on /choice deactivates session without retrying or restoring choice prompt', async () => {
  const fetchCalls = [];
  const { windowObj, listeners, clearPromptCalls, setPromptCalls, openWindowCalls } = loadIcebreaker({
    fetchImpl: async (url) => {
      fetchCalls.push(url);
      if (url.endsWith('icebreaker_scripts.json')) {
        return {
          ok: true,
          json: async () => ({
            days: {
              '1': {
                root: 'n1',
                nodes: {
                  n1: {
                    lineKey: 'l1',
                    options: [{ id: 'opt1', labelKey: 'o1', next: 'n2' }],
                  },
                  n2: { lineKey: 'l2', handoffKey: 'h1' },
                },
              },
            },
          }),
        };
      }
      if (url.includes('/locales/')) {
        return { ok: true, json: async () => ({ l1: 'Hello', o1: 'Hi', l2: 'Next' }) };
      }
      if (url.endsWith('/api/icebreaker/choice')) {
        return { ok: true, json: async () => ({ ok: true, skipped: 'stale_session', reason: 'session_id_mismatch' }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });

  const started = await windowObj.newUserIcebreaker.start('1');
  assert.equal(started, true);
  assert.ok(openWindowCalls.length >= 1, 'icebreaker start must open chat window');
  for (const callOpts of openWindowCalls) {
    assert.deepEqual(JSON.parse(JSON.stringify(callOpts)), { source: 'tutorial' });
  }
  assert.equal(windowObj.NekoNewUserIcebreakerState.isPeriodActive(), true);
  assert.ok(windowObj.newUserIcebreaker.getActiveSession());

  const beforePromptCount = setPromptCalls.length;
  const beforeClearCount = clearPromptCalls.length;
  const choiceListeners = listeners.get('neko:icebreaker-choice-selected') || [];
  assert.ok(choiceListeners.length >= 1);

  choiceListeners[0]({ detail: { choice: 'opt1' } });
  const settled = await waitFor(() => !windowObj.NekoNewUserIcebreakerState.isPeriodActive());
  assert.equal(settled, true, 'activeSession must be cleared');

  const choicePostCalls = fetchCalls.filter((u) => u.endsWith('/api/icebreaker/choice'));
  assert.equal(choicePostCalls.length, 1, 'should not retry /choice after stale_session');
  assert.equal(windowObj.NekoNewUserIcebreakerState.isPeriodActive(), false, 'activeSession must be cleared');
  assert.equal(windowObj.newUserIcebreaker.getActiveSession(), null);
  assert.equal(setPromptCalls.length, beforePromptCount, 'must not restore choice prompt after stale_session');
  assert.ok(clearPromptCalls.length > beforeClearCount, 'must clear choice prompt on stale_session');
});

test('F0489: stale_session on /speak returns false without deactivating active session', async () => {
  const { windowObj, openWindowCalls } = loadIcebreaker({
    fetchImpl: async (url) => {
      if (url.endsWith('icebreaker_scripts.json')) {
        return {
          ok: true,
          json: async () => ({
            days: {
              '1': {
                root: 'n1',
                nodes: {
                  n1: { lineKey: 'l1', options: [{ id: 'opt1', labelKey: 'o1', next: 'n2' }] },
                },
              },
            },
          }),
        };
      }
      if (url.includes('/locales/')) {
        return { ok: true, json: async () => ({ l1: 'Hello there', o1: 'Hi' }) };
      }
      if (url.endsWith('/api/icebreaker/speak')) {
        return { ok: true, json: async () => ({ ok: true, skipped: 'stale_session', reason: 'session_id_mismatch' }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });

  const started = await windowObj.newUserIcebreaker.start('1');
  assert.equal(started, true);
  assert.ok(openWindowCalls.length >= 1, 'icebreaker start must open chat window');
  for (const callOpts of openWindowCalls) {
    assert.deepEqual(JSON.parse(JSON.stringify(callOpts)), { source: 'tutorial' });
  }
  const activeBefore = windowObj.newUserIcebreaker.getActiveSession();
  assert.ok(activeBefore);

  const speakOk = await windowObj.newUserIcebreaker.speak('Hello again', '');
  assert.equal(speakOk, false);
  assert.equal(windowObj.NekoNewUserIcebreakerState.isPeriodActive(), true);
  assert.equal(windowObj.newUserIcebreaker.getActiveSession()?.sessionId, activeBefore.sessionId);
});

test('F0489: stale_session on /speak during free-text release still completes markDay and emits ended event', async () => {
  const fetchCalls = [];
  const { windowObj, listeners, dispatchedEvents, openWindowCalls } = loadIcebreaker({
    fetchImpl: async (url) => {
      fetchCalls.push(url);
      if (url.endsWith('icebreaker_scripts.json')) {
        return {
          ok: true,
          json: async () => ({
            days: {
              '1': {
                root: 'n1',
                fallback: { releaseKey: 'rel1', redirectKey: 'red1' },
                nodes: {
                  n1: { lineKey: 'l1', options: [{ id: 'A', labelKey: 'o1', next: 'n2' }] },
                  n2: { lineKey: 'l2', handoffKey: 'h1' },
                },
              },
            },
          }),
        };
      }
      if (url.includes('/locales/')) {
        return { ok: true, json: async () => ({ l1: 'Hello there', o1: 'Hi', rel1: 'Okay, go ahead', red1: 'Back to topic' }) };
      }
      if (url.endsWith('/api/icebreaker/free-text/interpret')) {
        return { ok: true, json: async () => ({ ok: true, action: 'release', reply: 'Go ahead', topic_state: 'hard_exit' }) };
      }
      if (url.endsWith('/api/icebreaker/speak')) {
        return { ok: true, json: async () => ({ ok: true, skipped: 'stale_session', reason: 'session_id_mismatch' }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });

  const started = await windowObj.newUserIcebreaker.start('1');
  assert.equal(started, true);
  assert.ok(openWindowCalls.length >= 1, 'icebreaker start must open chat window');
  for (const callOpts of openWindowCalls) {
    assert.deepEqual(JSON.parse(JSON.stringify(callOpts)), { source: 'tutorial' });
  }
  const freeTextListeners = listeners.get('neko:icebreaker-free-text-submitted') || [];
  assert.ok(freeTextListeners.length >= 1);

  freeTextListeners[0]({ detail: { text: 'Let us stop here', requestId: 'ft-1' } });
  const completed = await waitFor(() => windowObj.NekoNewUserIcebreakerState.hasCompletedDay('1'));
  assert.equal(completed, true, 'day 1 must be marked completed even when /speak returns stale_session');

  const store = windowObj.NekoNewUserIcebreakerState.readStore();
  assert.equal(store.days['1'].completed, true);
  assert.equal(store.days['1'].releasedByFreeText, true);
  assert.ok(fetchCalls.some((u) => u.endsWith('/api/icebreaker/route/end')), 'must call /route/end');
  const endedEvt = dispatchedEvents.find((e) => e.type === 'neko:new-user-icebreaker-ended');
  assert.ok(endedEvt, 'must emit neko:new-user-icebreaker-ended');
  assert.equal(endedEvt.detail.reason, 'free_text_release');
  assert.ok(!dispatchedEvents.some(e => e.type === candyChat));
});

test('F0489: late stale_session from superseded startForDay does not deactivate replacement session', async () => {
  let contextCallCount = 0;
  let resolveFirstContext = null;
  const { windowObj } = loadIcebreaker({
    fetchImpl: async (url) => {
      if (url.endsWith('icebreaker_scripts.json')) {
        return {
          ok: true,
          json: async () => ({
            days: {
              '1': {
                root: 'n1',
                nodes: {
                  n1: { lineKey: 'l1', options: [{ id: 'opt1', labelKey: 'o1', next: 'n2' }] },
                },
              },
            },
          }),
        };
      }
      if (url.includes('/locales/')) {
        return { ok: true, json: async () => ({ l1: 'Hello there', o1: 'Hi' }) };
      }
      if (url.endsWith('/api/icebreaker/context')) {
        contextCallCount += 1;
        if (contextCallCount === 1) {
          return new Promise((resolve) => {
            resolveFirstContext = () => resolve({
              ok: true,
              json: async () => ({ ok: true, skipped: 'stale_session', reason: 'session_id_mismatch' }),
            });
          });
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });

  const firstStartPromise = windowObj.newUserIcebreaker.start('1');
  const firstReachedContext = await waitFor(() => typeof resolveFirstContext === 'function');
  assert.equal(firstReachedContext, true);
  const firstSessionId = windowObj.newUserIcebreaker.getActiveSession()?.sessionId;
  assert.ok(firstSessionId);

  const secondStartPromise = windowObj.newUserIcebreaker.start('1');
  const replaced = await waitFor(() => {
    const active = windowObj.newUserIcebreaker.getActiveSession();
    return active && active.sessionId !== firstSessionId;
  });
  assert.equal(replaced, true);
  const replacementSession = windowObj.newUserIcebreaker.getActiveSession();
  assert.ok(replacementSession);

  resolveFirstContext();
  const [firstStarted, secondStarted] = await Promise.all([firstStartPromise, secondStartPromise]);
  assert.equal(firstStarted, false);
  assert.equal(secondStarted, true);
  assert.equal(windowObj.NekoNewUserIcebreakerState.isPeriodActive(), true);
  assert.equal(windowObj.newUserIcebreaker.getActiveSession()?.sessionId, replacementSession.sessionId);
});

test('F0489: stale_session on /context deactivates active icebreaker session', async () => {
  const { windowObj } = loadIcebreaker({
    fetchImpl: async (url) => {
      if (url.endsWith('icebreaker_scripts.json')) {
        return {
          ok: true,
          json: async () => ({
            days: {
              '1': {
                root: 'n1',
                nodes: {
                  n1: { lineKey: 'l1', options: [{ id: 'opt1', labelKey: 'o1', next: 'n2' }] },
                },
              },
            },
          }),
        };
      }
      if (url.includes('/locales/')) {
        return { ok: true, json: async () => ({ l1: 'Hello there', o1: 'Hi' }) };
      }
      if (url.endsWith('/api/icebreaker/context')) {
        return { ok: true, json: async () => ({ ok: true, skipped: 'stale_session', reason: 'session_id_mismatch' }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });

  const started = await windowObj.newUserIcebreaker.start('1');
  assert.equal(started, false);
  assert.equal(windowObj.NekoNewUserIcebreakerState.isPeriodActive(), false);
  assert.equal(windowObj.newUserIcebreaker.getActiveSession(), null);
});

const candyChat = 'neko:yui15-candy-chat';
const offers = f => f.events.filter(e => e.type === candyChat);

function assertCandyChat(f, branch, claimed = false) {
  const events = offers(f);
  assert.equal(events.length, 1);
  assert.equal(events[0].cancelable, true);
  assert.equal(events[0].defaultPrevented, claimed);
  assert.deepEqual({...events[0].detail}, {
    branch, sessionId: f.prompts[0].sessionId, lanlanName: 'Neko',
  });
  assert.equal(f.bridge.includes(candyChat), false);
  assert.equal(f.bridge.filter(k => k === 'icebreaker_galgame_handoff').length, claimed ? 0 : 1);
  assert.equal(f.events.filter(e => e.type === 'neko:icebreaker-galgame-handoff').length, claimed ? 0 : 1);
  assert.equal(f.events.filter(e => e.type === 'neko:new-user-icebreaker-ended').length, 1);
}

// Day 1 in the live fifteen-day tutorial. Old numbered snapshots above keep
// exercising the original graph. The fixture below shares their real chat bridge.
async function shortMeeting({ lang = 'zh-CN', decisions = [], restore, desktop = false, play, request, now, boolAck,
  prior = 'icebreaker-day1-candy-prior', owner, expectPrompt = true, replay = false, prepareSeat, prepareAfterChat, stateUnavailable, appState,
  waitForOpening = true, stored } = {}) {
  const lines = require('../../static/tutorial/yui15/dialogue/' + lang + '.json');
  const locale = require('../../static/tutorial/icebreaker/locales/' + lang + '.json');
  const messages = [], prompts = [], calls = [], clips = [], attempts = [], bridge = [];
  const { windowObj: page, setPromptCalls, clearPromptCalls: cleared, dispatchedEvents: events } = loadIcebreaker({
    now,
    setup(win) {
      if (appState) win.appState = appState;
      if (boolAck) win.reactChatWindowHost.appendMessage = async () => true;
      win.i18next = { language: lang };
      win.__NEKO_MULTI_WINDOW__ = desktop || !!restore;
      win.nekoElectronIcebreakerBridge = {send(m) {
        bridge.push(m.action);
        if (m.action === 'icebreaker_append_chat_message') messages.push(m.message);
        if (m.action === 'icebreaker_set_choice_prompt') prompts.push(m.prompt);
      }};
      win.NekoFaceBridge = {presenceReady: true, playIcebreakerReaction() { attempts.push('legacy'); }};
      win.NekoYui15 = {
        prepareSeat: prepareSeat || (async () => true),
        ...(prepareAfterChat ? {prepareAfterChat: () => prepareAfterChat(win)} : {}),
        getLine: id => lines['0-' + id],
        async playSeat(id, opts) {
          clips.push(id);
          assert.ok(!Object.hasOwn(opts, 'seatName'));
          return play ? play(id, opts) : true;
        },
      };
      if (restore) {
        win.__NEKO_MANAGED_WINDOW_REBUILD__ = true;
        win.localStorage.setItem('neko.new_user_icebreaker.v1', stored || JSON.stringify({
          version: 1, days: { 1: { nodeId: restore, sessionId: prior, lanlanName: 'Neko',
            started: true, completed: false, updatedAt: Date.now() } },
        }));
      }
    },
    fetchImpl: async (url, req) => {
      const ok = data => ({ok: true, json: async () => data});
      if (url.endsWith('icebreaker_scripts.json')) return ok(require('../../static/tutorial/icebreaker/icebreaker_scripts.json'));
      if (url.includes('/locales/')) return ok(locale);
      if (url.includes('/route/state')) {
        if (stateUnavailable) throw new Error('offline');
        return ok({ok: true, state: {icebreaker_active: !!owner, session_id: owner}});
      }
      const route = url.replace('/api/icebreaker/', '');
      calls.push({route, body: JSON.parse(req.body)});
      const response = await request?.(route, calls.at(-1).body, req);
      if (response) return ok(response);
      if (route === 'free-text/interpret') return ok({ok: true, ...decisions.shift()});
      return ok({ok: true});
    }
  });
  const session = () => page.newUserIcebreaker.getActiveSession();
  const emit = (type, detail) => page.dispatchEvent(new page.CustomEvent(type, {detail}));
  const submit = (input, free = false) => {
    const detail = free ? {text: input, requestId: 'typed-' + calls.length} : {choice: input};
    emit(free ? 'neko:icebreaker-free-text-submitted' : 'neko:icebreaker-choice-selected',
        {...detail, sessionId: session().sessionId});
  };
  if (!restore) {
    const detail = {yui15: true, replay, page: 'home', day: 1, endState: {day: 1, ended: true, outcome: 'complete', endedAt: Date.now()}};
    emit('neko:avatar-floating-guide-complete', detail);
    emit('neko:tutorial-completed', detail);
  }
  if (waitForOpening) {
    if (expectPrompt) assert.ok(await waitFor(() => prompts.length > 0));
    else assert.ok(await waitFor(() => !page.NekoNewUserIcebreakerState.isPeriodActive()));
  }
  const hiding = () => waitFor(() => session()?.nodeId === 'seat-1604'
    && !session()?.choiceInFlight && !session()?.freeTextInFlight);
  return {calls, page, session, prompts, clips, messages, submit, emit, hiding, attempts, setPromptCalls, events, bridge, cleared};
}

test('both questions bind immediately; only the media end reveals the choices after a cold start', async () => {
  const lines = require('../../static/tutorial/yui15/dialogue/zh-CN.json');
  const pending = {};
  let now = Date.now();
  const f = await shortMeeting({now: () => now, boolAck: true, play(id, {onTime}) {
    if (id === 1601 || id === 1604) return new Promise(resolve => { pending[id] = {onTime, resolve}; });
    return true;
  }});
  for (const id of [1601, 1604]) {
    const {onTime, resolve} = pending[id];
    const {duration, cues} = lines['0-' + id];
    const first = f.prompts.at(-1), count = f.prompts.length;
    assert.equal(first.seatStage, 'question');
    assert.ok(first.revealDelayMs > duration * 1000 + 650);
    const message = f.messages.at(-1);
    const cueList = () => f.events.filter(e => e.type === 'neko:yui15-seat-cue' && e.detail.clip === id)
      .map(e => [e.detail.messageId, e.detail.sessionId, e.detail.index, e.detail.text]);
    assert.equal(message.icebreaker.seatSessionId, first.sessionId);
    assert.equal(f.events.filter(e => e.type === 'neko:yui15-seat-caption').at(-1).detail.message.id, message.id);
    assert.ok(!f.events.some(e => e.type === 'neko-compact-caption-update'));
    onTime(0);
    now += 650;
    onTime(0);
    assert.deepEqual(cueList(), []);
    for (const [start] of cues) {
      onTime(start + .01);
      onTime(start + .02);
    }
    now += duration * 1000;
    onTime(duration);
    assert.equal(f.prompts.length, count, 'an MP3 can have padding after the final cue');
    const expected = cues.map(([,text], i) => [message.id, first.sessionId, i, text]);
    assert.deepEqual(cueList(), expected);
    resolve(true);
    assert.ok(await waitFor(() => f.prompts.length === count + 1));
    assert.deepEqual({...f.prompts.at(-1)}, {...first, revealDelayMs: 0});
    const held = [...expected, expected.at(-1)];
    assert.deepEqual(cueList(), held);
    assert.equal(f.events.filter(e => e.type === 'neko:yui15-seat-cue').at(-1).detail.waiting, true);
    f.submit('A');
    assert.deepEqual(cueList(), [...held, [message.id, first.sessionId, -1, '']]);
    if (id === 1601) assert.ok(await f.hiding());
  }
  assert.ok(await waitFor(() => !f.session()));
  assert.deepEqual(f.clips, [1601, 1602, 1604, 1605]);
});

test('a failed switch during the question preserves the remaining delay and the original audio', async () => {
  let now = Date.now(), finish;
  const f = await shortMeeting({now: () => now, play: () => new Promise(resolve => { finish = resolve; })});
  const first = f.prompts.at(-1);
  now += 500;
  f.emit('neko-character-switch-settled');
  assert.equal(f.prompts.at(-1).revealDelayMs, first.revealDelayMs - 500);
  finish(true);
  assert.ok(await waitFor(() => f.setPromptCalls.at(-1)?.revealDelayMs === 0));
  assert.deepEqual(f.clips, [1601]);
  assert.equal(currentSkip(f)(), true);
});

test('an early written reply interrupts either question and stale playback cannot restore it', async () => {
  const pending = [];
  const f = await shortMeeting({desktop:true, decisions: [
    {action: 'choose', choice: 'B'}, {action: 'choose', choice: 'B'}
  ], play(id, opts) {
    if (id === 1601 || id === 1604) return new Promise(resolve => pending.push({...opts, resolve}));
    return true;
  }});
  f.submit('数到三', true);
  assert.ok(await f.hiding());
  assert.ok(pending[0].signal.aborted);
  pending[0].onTime(.7);
  pending[0].resolve(true);
  f.submit('在你的猫耳朵后面', true);
  assert.ok(await waitFor(() => !f.session()));
  assert.ok(pending[1].signal.aborted);
  pending[1].resolve(true);
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.deepEqual(f.clips, [1601, 1603, 1604, 1606]);
  assert.deepEqual(f.prompts.map(p => p.seatStage), ['question', 'waiting', 'question', 'waiting']);
  assert.equal(f.events.filter(e => e.type === 'neko:yui15-seat-cue' && e.detail.index !== -1).length, 0);
  assert.equal(f.calls.filter(c => c.route === 'free-text/interpret').length, 2);
});

test('the host fallback deadline does not trigger a duplicate reveal on a late player callback', async () => {
  let now = Date.now(), end;
  const f = await shortMeeting({desktop: true, now: () => now, play() {
    return new Promise(resolve => { end = resolve; });
  }});
  const delayed = f.prompts[0];
  assert.ok(Number.isFinite(delayed.revealDelayMs) && delayed.revealDelayMs > 0);
  assert.equal(delayed.options.length, 2);
  now += delayed.revealDelayMs + 1;
  end(true);
  assert.ok(await waitFor(() => f.events.some(e => e.type === 'neko:yui15-seat-cue' && e.detail.waiting)));
  assert.equal(f.prompts.length, 1);
  assert.equal(currentSkip(f)(), true);
  assert.equal(f.events.filter(e => e.type === 'neko:yui15-seat-cue').at(-1).detail.index, -1);
});

test('all eight locales: both eye prompts and both hiding places have one real ending', async () => {
  for (const lang of ['zh-CN', 'zh-TW', 'ja', 'ko', 'en', 'pt', 'es', 'ru']) {
    const labels = require('../../static/tutorial/icebreaker/locales/' + lang + '.json');
    for (const first of ['A', 'B']) for (const last of ['A', 'B']) {
      const f = await shortMeeting({lang, desktop: first === 'B'});
      const calls = route => f.calls.filter(c => c.route === route);
      const ending = last === 'A' ? 1605 : 1606;
      assert.match(f.session().sessionId, /^icebreaker-day1-candy-/);
      assert.deepEqual(Array.from(f.prompts[0].options, o => o.label), [labels['seat.yes'], labels['seat.no']]);
      f.submit(first);
      assert.ok(await f.hiding());
      assert.deepEqual(Array.from(f.prompts.at(-1).options, o => o.label),
        [labels['seat.cushion'], labels['seat.ear']]);
      f.submit(last);
      assert.ok(await waitFor(() => !f.session()));
      assert.deepEqual(f.clips, [1601, first === 'A' ? 1602 : 1603, 1604, ending]);
      assert.deepEqual(f.attempts, []);
      assert.equal(calls('route/start').length, 1);
      assert.equal(calls('speak').length + calls('free-text/interpret').length, 0);
      assert.deepEqual(calls('route/end').map(c => c.body.reason), ['icebreaker_handoff']);
      assert.deepEqual(calls('choice').map(c => c.body.choice), [first]);
      const user = f.messages.filter(m => m.role === 'user');
      assert.deepEqual(user.map(m => m.blocks[0].text), [
        labels[first === 'A' ? 'seat.yes' : 'seat.no'], labels[last === 'A' ? 'seat.cushion' : 'seat.ear']
      ]);
      assert.equal(user[1].icebreaker.seatLocal, true);
      assert.ok(user.every(m => m.icebreaker.seatSessionId === f.prompts[0].sessionId));
      assert.equal(f.messages.length, 6);
      const context = calls('context').map(c => c.body);
      assert.deepEqual(context.map(c => c.text), f.messages.filter(m => !m.icebreaker.seatLocal).map(m => m.blocks[0].text));
      assert.deepEqual(context.filter(c => c.event.handoff).map(c => c.event.node_id), ['seat-' + ending]);
      assert.equal(f.page.NekoNewUserIcebreakerState.readStore().days['1'].nodeId, 'seat-' + ending);
      assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay('1'), true);
      assert.deepEqual(f.prompts.map(p => p.seatStage), ['question', 'question', 'waiting', 'question', 'question', 'waiting']);
      assert.deepEqual(f.prompts.map(p => p.day1SeatHint), ['seat', 'seat', undefined, 'hide', 'hide', undefined]);
      assert.deepEqual(f.prompts.map(p => p.revealDelayMs > 0), [true, false, false, true, false, false]);
      assert.ok(f.prompts.filter(p => p.seatStage === 'waiting').every(p => !p.options.length));
      assert.equal(f.setPromptCalls.length, first === 'A' ? 6 : 0);
      assertCandyChat(f, last === 'A' ? 'cushion' : 'ear');
    }
  }
});

test('typed actions keep the original words and never send a second choice or the hiding text to context', async () => {
  for (const [choice, action, ending] of [
    ['A', '（我悄悄把糖塞进你的坐垫底下）', 1605],
    ['B', '我把棒棒糖别在你左耳朵后面啦', 1606],
  ]) {
    const first = '闭眼，先数到三再睁开哦';
    const f = await shortMeeting({decisions: [{action: 'choose', choice: 'B'}, {action: 'choose', choice}]});
    f.page.addEventListener(candyChat, e => e.preventDefault());
    f.submit(first, true);
    assert.ok(await f.hiding());
    f.submit(action, true);
    assert.ok(await waitFor(() => !f.session()));
    assert.deepEqual(f.clips, [1601, 1603, 1604, ending]);
    const calls = route => f.calls.filter(c => c.route === route).map(c => c.body);
    assert.deepEqual(calls('free-text/interpret').map(c => c.user_text), [first, action]);
    assert.deepEqual(calls('choice').map(c => [c.choice, c.label]), [['B', '']]);
    assert.deepEqual(f.messages.filter(m => m.role === 'user').map(m => m.blocks[0].text), [first, action]);
    assert.deepEqual(calls('context').filter(c => c.role === 'user').map(c => c.text), [first]);
    assert.ok(!JSON.stringify([calls('context'), calls('choice'), f.page.NekoNewUserIcebreakerState.readStore()]).includes(action));
    assertCandyChat(f, choice === 'A' ? 'cushion' : 'ear', true);
  }
});

test('a clarification keeps the hiding prompt, a new topic is handed off once without guessing a location', async () => {
  const f = await shortMeeting({restore: 'seat-1604', decisions: [
    {action: 'respond_and_keep_options', reply: '我还闭着眼呢。'},
    {action: 'release', reply: '午饭想吃面吗？'},
  ]});
  assert.deepEqual(f.clips, []);
  f.submit('等等，还没藏好。', true);
  assert.ok(await waitFor(() => f.prompts.length === 3 && !f.session().freeTextInFlight));
  assert.equal(f.prompts.at(-1).day1SeatHint, 'hide');
  f.submit('对了，咱们午饭吃什么？', true);
  assert.ok(await waitFor(() => !f.session()));
  assert.deepEqual(f.clips, []);
  assert.equal(f.calls.filter(c => c.route === 'free-text/interpret').length, 2);
  assert.equal(f.calls.filter(c => c.route === 'context' && c.body.text === '对了，咱们午饭吃什么？').length, 1);
  assert.equal(f.messages.at(-1).blocks[0].text, '午饭想吃面吗？');
  assert.deepEqual(offers(f), []);
});

test('an improvised hiding place stays on stage until its own audio ends and the route releases', async () => {
  let ack, scene, openEyes;
  const action = '（我吃掉糖，摊开一张空糖纸）';
  const reply = '糖纸都在这儿了，糖去哪儿啦？';
  const f = await shortMeeting({desktop: true, restore: 'seat-1604',
    decisions: [{action: 'release', topic_state: 'on_topic', reply}],
    request(route, body) {
      if (route === 'context' && body.role === 'assistant') openEyes = sceneSignals(f, 'response');
      if (route === 'speak') return {ok: true, audio_sent: true, speech_id: 'scene'};
      if (route === 'route/end') return new Promise(resolve => { ack = resolve; });
    }});
  scene = onlyScene(f);
  const seen = [];
  f.page.addEventListener(candyChat, e => {
    seen.push([f.session(), scene.aborted, f.bridge.at(-1), f.page.NekoNewUserIcebreakerState.hasCompletedDay(1)]);
    e.preventDefault();
  });
  f.page.NekoSpeechPlaybackState = {speechId: 'scene', ended: true, updatedAt: Date.now() - 60000};
  f.submit(action, true);
  assert.ok(await waitFor(() => f.calls.some(c => c.route === 'speak')));
  assert.deepEqual(openEyes, [scene]);
  assert.equal(onlyScene(f), scene);
  f.emit('neko-speech-playback-state', {speechId: 'other', ended: true, reason: 'speech_cancel'});
  f.emit('neko-speech-playback-state', {speechId: 'scene', ended: true, updatedAt: Date.now() - 60000});
  f.emit('neko-speech-playback-state', {speechId: 'scene', active: false, ended: false, reason: 'source_ended'});
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(ack, undefined);
  assert.equal(f.prompts.at(-1).seatStage, 'waiting');
  assert.ok(!f.bridge.includes('icebreaker_clear_choice_prompt'));
  assert.deepEqual(f.clips, []);
  const context = f.calls.filter(c => c.route === 'context').map(c => c.body);
  assert.deepEqual(context.map(c => [c.role, c.text]), [['user', action], ['assistant', reply]]);
  assert.ok(context[0].request_id && context[0].request_id === context[1].request_id);
  assert.deepEqual(f.messages.map(m => m.blocks[0].text), [action, reply]);
  f.emit('neko-speech-playback-state', {
    speechId: 'scene', active: false, ended: true, updatedAt: Date.now(), reason: 'speech_end'
  });
  assert.ok(await waitFor(() => ack));
  assert.equal(onlyScene(f), scene);
  assert.deepEqual(offers(f), []);
  ack({ok: true});
  assert.ok(await waitFor(() => !f.session()));
  endedOnce(f, scene);
  assert.deepEqual(seen, [[null, true, 'icebreaker_clear_choice_prompt', true]]);
  assertCandyChat(f, 'other', true);
  assert.ok(f.bridge.includes('icebreaker_clear_choice_prompt'));
  assert.deepEqual(f.calls.map(c => c.route), ['route/start', 'free-text/interpret', 'context', 'context', 'speak', 'route/end']);
  assert.ok(!JSON.stringify(f.page.NekoNewUserIcebreakerState.readStore()).includes(action));
});

test('failed, silent, unnumbered or already finished speech never blocks the local handoff', async () => {
  for (const speech of [
    {ok: false, speech_id: 'failed', audio_sent: true},
    {ok: true, speech_id: 'silent', audio_sent: false},
    {ok: true, audio_sent: true},
    {ok: true, speech_id: 'cached', audio_sent: true},
  ]) {
    const f = await shortMeeting({restore: 'seat-1604',
      decisions: [{action: 'release', topic_state: 'on_topic', reply: '我看见糖纸了！'}],
      request(route) {
        if (route !== 'speak') return;
        if (speech.speech_id === 'cached') f.page.NekoSpeechPlaybackState = {
          updatedAt: Date.now(), speechId: 'cached', active: false, ended: true, reason: 'speech_end',
        };
        return speech;
      }});
    const scene = onlyScene(f);
    f.submit('（交出糖纸）', true);
    assert.ok(await waitFor(() => !f.session()));
    endedOnce(f, scene);
    assert.deepEqual(f.calls.filter(c => c.route === 'route/end').map(c => c.body.reason),
      ['icebreaker_free_text_release']);
  }
});

test('a silent improvised answer gets the full compact reading window before teardown', async () => {
  let finishReading;
  const reply = '糖纸都交出来了，糖去哪里啦？';
  const f = await shortMeeting({restore: 'seat-1604', now: () => 50000,
    decisions: [{action: 'release', topic_state: 'on_topic', reply}],
    request(route) { if (route === 'speak') return {ok: true, audio_sent: false}; }});
  const scene = onlyScene(f);
  const timer = f.page.setTimeout;
  f.page.setTimeout = (fn, delay) => {
    if (delay >= 700 + Array.from(reply).length * 125 && delay <= 9000) {
      finishReading = fn;
      return 1;
    }
    return timer(fn, delay);
  };
  f.submit('（翻开手心，给你一张糖纸）', true);
  assert.ok(await waitFor(() => finishReading));
  assert.equal(onlyScene(f), scene);
  assert.ok(!f.calls.some(c => c.route === 'route/end'));
  assert.deepEqual(offers(f), []);
  finishReading();
  assert.ok(await waitFor(() => !f.session()));
  endedOnce(f, scene);
  assertCandyChat(f, 'other');
});

test('only a matching playback cancellation retires a live answer', async () => {
  const f = await shortMeeting({restore: 'seat-1604',
    decisions: [{action: 'release', topic_state: 'on_topic', reply: '糖纸呢？'}],
    request(route) { if (route === 'speak') return {ok: true, audio_sent: true, speech_id: 'current'}; }});
  const scene = onlyScene(f);
  f.submit('（交出糖纸）', true);
  assert.ok(await waitFor(() => f.calls.some(c => c.route === 'speak')));
  f.emit('neko-speech-playback-state', {speechId: null, ended: true, reason: 'clear_audio_queue'});
  assert.equal(onlyScene(f), scene);
  f.emit('neko-speech-playback-state', {
    speechId: 'current', updatedAt: Date.now(), active: false, ended: true, reason: 'speech_cancel',
  });
  assert.ok(await waitFor(() => f.calls.some(c => c.route === 'route/end')));
  endedOnce(f, scene);
  assert.deepEqual(f.calls.filter(c => c.route === 'route/end').map(c => c.body.reason),
    ['icebreaker_seat_interrupted']);
  assert.deepEqual(offers(f), []);
  assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
});

test('skipping a live answer aborts the pending speech or end wait without a second route request', async () => {
  for (const phase of ['speech', 'ack', 'interrupt']) {
    let signal, resume;
    const f = await shortMeeting({restore: 'seat-1604',
      decisions: [{action: 'release', topic_state: 'on_topic', reply: '咦，好响的糖纸！'}],
      request(route, _, req) {
        if (route === 'speak' && phase !== 'ack') {
          signal = req.signal;
          return new Promise(resolve => { resume = resolve; });
        }
        if (route === 'route/end' && phase === 'ack') return new Promise(resolve => { resume = resolve; });
      }});
    const scene = onlyScene(f);
    f.submit('（把空糖纸递给你）', true);
    assert.ok(await waitFor(() => resume));
    assert.equal(onlyScene(f), scene);
    if (phase === 'interrupt') f.emit('neko:voice-session-started');
    else assert.equal(currentSkip(f)(), true);
    endedOnce(f, scene);
    if (signal) assert.equal(signal.aborted, true);
    assert.equal(f.session(), null);
    resume({ok: true});
    await new Promise(resolve => setTimeout(resolve, 15));
    assert.deepEqual(f.clips, []);
    assert.equal(f.calls.filter(c => c.route === 'route/end').length, 1);
    assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
    assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay(1), false);
  }
});

test('the scene response is exclusive to a nonempty on-topic reply at the hiding question', async () => {
  for (const [restore, topic_state, reply] of [
    ['seat-1604', 'hard_exit', '好，那先不玩了。'],
    ['seat-1604', 'soft_derail', '我们聊别的。'],
    ['seat-1604', 'on_topic', ''],
    ['seat-1601', 'on_topic', '好，听你的。'],
  ]) {
    const f = await shortMeeting({restore, decisions: [{action:'release', topic_state, reply}]});
    const scene = onlyScene(f);
    f.submit('随便聊聊吧', true);
    assert.ok(await waitFor(() => !f.session()));
    assert.deepEqual(sceneSignals(f, 'response'), []);
    assert.deepEqual(offers(f), []);
    assert.deepEqual(f.clips, []);
    endedOnce(f, scene);
  }
});

for (const restore of [undefined, 'seat-1604']) {
  test('changing UI language during ' + (restore || 'seat-1601') + ' keeps one playable answer', async () => {
    const f = await shortMeeting({restore, decisions:[{action:'choose', choice:'B'}]});
    const original = f.page.NekoYui15.getLine;
    f.page.i18next.language = 'en';
    f.page.NekoYui15.getLine = () => null;
    f.emit('localechange');
    if (!restore) {
      f.submit('A');
      assert.ok(await f.hiding());
    }
    f.submit(restore ? 'B' : '藏在耳朵里', !restore);
    assert.ok(await waitFor(() => !f.session()));
    assert.deepEqual(f.clips, restore ? [1606] : [1601, 1602, 1604, 1606]);
    assert.equal(f.messages.filter(m => m.role === 'user').length, restore ? 1 : 2);
    assert.equal(f.messages.at(-1).blocks[0].text, original(1606).text);
    assert.equal(f.calls.find(c => c.route === 'route/end').body.render_language, 'en');
    if (!restore) {
      const body = f.calls.find(c => c.route === 'free-text/interpret').body;
      assert.equal(body.assistant_line, original(1604).text);
      assert.equal(body.render_language, 'zh-CN');
    }
    assertCandyChat(f, 'ear');
  });
}

test('rollback during the spoken hiding reply preserves its handoff', async () => {
  const f = await shortMeeting({restore:'seat-1604',
    decisions:[{action:'release', topic_state:'on_topic', reply:'找到糖了！'}],
    request(route) { if (route === 'speak') return {ok:true, audio_sent:true, speech_id:'scene'}; }});
  f.submit('糖藏在蝴蝶结里', true);
  assert.ok(await waitFor(() => f.calls.some(c => c.route === 'speak')));
  const settle = startPetSwitch(f);
  settle();
  assert.ok(f.session());
  f.emit('neko-speech-playback-state', {
    speechId:'scene', active:false, ended:true, updatedAt:Date.now(), reason:'speech_end'
  });
  assert.ok(await waitFor(() => !f.session()));
  assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay(1), true);
  assertCandyChat(f, 'other');
});

async function assertSeatDoesNotResume(f) {
  const stored = f.page.localStorage.getItem('neko.new_user_icebreaker.v1');
  const calls = [];
  const reload = loadIcebreaker({
    setup(page) {
      page.__NEKO_MULTI_WINDOW__ = page.__NEKO_MANAGED_WINDOW_REBUILD__ = true;
      page.localStorage.setItem('neko.new_user_icebreaker.v1', stored);
    },
    fetchImpl: async url => { calls.push(url); return {ok: false}; },
  });
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(reload.windowObj.newUserIcebreaker.getActiveSession(), null);
  assert.deepEqual(calls, []);
}

test('rebuild during a clarification keeps the unanswered seat question resumable', async () => {
  let acknowledge;
  const f = await shortMeeting({restore:'seat-1601',
    decisions:[{action:'respond_and_keep_options', reply:'我往边上挪一点？'}],
    request(route, body) {
      if (route === 'context' && body.role === 'assistant') return new Promise(resolve => { acknowledge = resolve; });
    }});
  f.submit('沙发上还有空位吗？', true);
  assert.ok(await waitFor(() => acknowledge));
  f.emit('pagehide');
  acknowledge({ok:true});
  await new Promise(resolve => setImmediate(resolve));
  const record = f.page.NekoNewUserIcebreakerState.readStore().days['1'];
  assert.equal(record.seatInterrupted, undefined);
  assert.equal(record.completed, false);
  assert.equal(record.nodeId, 'seat-1601');
});

for (const [node, role] of [['seat-1601', 'assistant'], ['seat-1604', 'user'], ['seat-1604', 'assistant']]) {
  test('rebuild after leaving ' + node + ' while saving the ' + role + ' line retires the question', async () => {
    let acknowledge;
    const reply = '好，换个话题。';
    const f = await shortMeeting({restore:node, decisions:[{action:'release', topic_state:'hard_exit', reply}],
      request(route, body) {
        if (route === 'context' && body.role === role) return new Promise(resolve => { acknowledge = resolve; });
      }});
    f.submit('聊点别的吧', true);
    assert.ok(await waitFor(() => acknowledge));
    assert.equal(f.messages.some(m => m.blocks[0].text === reply), role === 'assistant');
    assert.ok(!f.session().releasedByFreeText);
    f.emit('pagehide');
    acknowledge({ok:true});
    await assertSeatDoesNotResume(f);
    const record = f.page.NekoNewUserIcebreakerState.readStore().days['1'];
    assert.equal(record.seatInterrupted, true);
    assert.equal(record.completed, false);
    assert.equal(f.calls.filter(c => c.route === 'route/end').length, 1);
    assert.ok(!f.calls.some(c => c.route === 'speak'));
    assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
    assert.deepEqual(offers(f), []);
  });
}

for (const outcome of ['commit', 'rollback', 'rebuild']) {
  test('an off-topic ending waits for character switch ' + outcome, async () => {
    let acknowledge;
    const f = await shortMeeting({restore:'seat-1604',
      decisions:[{action:'release', topic_state:'hard_exit', reply:'好，换个话题。'}],
      request(route) {
        if (route === 'speak') return {ok:true, audio_sent:false};
        if (route === 'route/end') return new Promise(resolve => { acknowledge = resolve; });
      }});
    f.submit('换个话题吧', true);
    assert.ok(await waitFor(() => acknowledge));
    const settle = startPetSwitch(f);
    acknowledge({ok:true});
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
    if (outcome === 'rebuild') {
      assert.equal(f.session()?.releasedByFreeText, true);
      f.emit('pagehide');
    }
    settle(outcome === 'commit');
    assert.ok(await waitFor(() => !f.session()));
    if (outcome === 'rebuild') {
      await assertSeatDoesNotResume(f);
      assert.equal(f.page.NekoNewUserIcebreakerState.readStore().days['1'].seatInterrupted, true);
    }
    assert.equal(f.calls.filter(c => c.route === 'route/end').length, 1);
    assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay(1), outcome === 'rollback');
    assert.equal(f.bridge.filter(k => k === 'icebreaker_galgame_handoff').length, outcome === 'rollback' ? 1 : 0);
    assert.deepEqual(offers(f), []);
  });
}

test('the final clip and its route acknowledgement both own the composer', async () => {
  for (const [choice, ending] of [['A', 1605], ['B', 1606]]) {
    let finish, ack;
    const f = await shortMeeting({desktop: true, restore: 'seat-1604',
      play(id) {
        assert.equal(id, ending);
        return new Promise(resolve => { finish = resolve; });
      },
      request(route) { if (route === 'route/end') return new Promise(resolve => { ack = resolve; }); },
    });
    const held = () => {
      assert.deepEqual(offers(f), []);
      assert.equal(f.prompts.at(-1).seatStage, 'waiting');
      assert.ok(!f.bridge.includes('icebreaker_clear_choice_prompt'));
      assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
      f.submit('ordinary draft', true);
      f.submit(choice);
      assert.equal(f.calls.filter(c => c.route === 'free-text/interpret').length, 0);
      assert.equal(f.messages.length, 2);
    };
    f.submit(choice);
    assert.ok(await waitFor(() => finish));
    held();
    finish(true);
    assert.ok(await waitFor(() => ack));
    held();
    ack({ok: true});
    assert.ok(await waitFor(() => !f.session()));
    assert.deepEqual(f.clips, [ending]);
    assert.deepEqual(f.bridge.slice(-2), ['icebreaker_clear_choice_prompt', 'icebreaker_galgame_handoff']);
    assertCandyChat(f, choice === 'A' ? 'cushion' : 'ear');
  }
});

for (const typed of [false, true]) {
  for (const timing of ['before receipt', 'after receipt', 'switch committed']) {
    test('candy handoff after ' + (typed ? 'typed' : 'button') + ' ending: ' + timing, async () => {
      let acknowledge;
      const f = await shortMeeting({restore:'seat-1604',
        decisions:[{action:'release', topic_state:'on_topic', reply:'找到糖啦！'}],
        request(route) {
          if (route === 'speak') return {ok:true, audio_sent:false};
          if (route === 'route/end') return new Promise(resolve => { acknowledge = resolve; });
        }});
      f.page.addEventListener(candyChat, event => event.preventDefault());
      f.submit(typed ? '藏在蝴蝶结里' : 'A', typed);
      assert.ok(await waitFor(() => acknowledge));
      const settle = startPetSwitch(f);
      if (timing === 'before receipt') settle();
      acknowledge({ok:true});
      if (timing !== 'before receipt') {
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(offers(f), []);
        assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
        settle(timing === 'switch committed');
      }
      assert.ok(await waitFor(() => !f.session()));
      assert.equal(f.calls.filter(c => c.route === 'route/end').length, 1);
      if (timing === 'switch committed') {
        assert.deepEqual(offers(f), []);
        assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
        assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay(1), false);
      } else {
        assertCandyChat(f, typed ? 'other' : 'cushion', true);
        assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay(1), true);
      }
    });
  }
}

test('leaving with a pending route acknowledgement releases the prompt without a late handoff', async () => {
  let ack;
  const f = await shortMeeting({restore: 'seat-1604',
    request(route) { if (route === 'route/end') return new Promise(resolve => { ack = resolve; }); }});
  f.submit('B');
  assert.ok(await waitFor(() => ack));
  f.emit('pagehide');
  assert.equal(f.session(), null);
  assert.equal(f.bridge.at(-1), 'icebreaker_clear_choice_prompt');
  ack({ok: true});
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.deepEqual(offers(f), []);
  assert.equal(f.calls.filter(c => c.route === 'route/end').length, 1);
  assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
  assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay('1'), false);
});

test('a superseded ending releases its own waiting prompt and leaves the new route intact', async () => {
  const f = await shortMeeting({desktop: true, owner: 'another',
    request(route) { if (route === 'route/end') return {ok: false, reason: 'session_id_mismatch'}; }});
  f.submit('B');
  assert.ok(await f.hiding());
  f.submit('A');
  assert.ok(await waitFor(() => !f.session()));
  assert.equal(f.bridge.at(-1), 'icebreaker_clear_choice_prompt');
  assert.equal(f.calls.filter(c => c.route === 'route/end').length, 1);
  assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
  assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay('1'), false);
});

test('the Web handoff runs after releasing the composer and cancelling it prevents both legacy requests', async () => {
  const f = await shortMeeting();
  const seen = [];
  f.page.addEventListener(candyChat, event => {
    seen.push([f.session(), f.page.NekoNewUserIcebreakerState.isPeriodActive(), f.cleared.at(-1)]);
    event.preventDefault();
  });
  f.submit('A');
  assert.ok(await f.hiding());
  assert.deepEqual(offers(f), []);
  f.submit('B');
  assert.ok(await waitFor(() => !f.session()));
  assert.deepEqual(seen, [[null, false, f.prompts[0].sessionId]]);
  assertCandyChat(f, 'ear', true);
});

test('a new hiding action can end quietly without disclosing the action or the reply in the event', async () => {
  const f = await shortMeeting({
    decisions: [{action:'release', topic_state:'on_topic', reply:'没想到糖藏在蝴蝶结里！'}],
    request(route) { if (route === 'speak') return {ok:true, audio_sent:false}; },
  });
  f.submit('B');
  assert.ok(await f.hiding());
  f.submit('（把糖藏进蝴蝶结）', true);
  assert.ok(await waitFor(() => !f.session()));
  assert.deepEqual(f.clips, [1601, 1603, 1604]);
  assertCandyChat(f, 'other');
});

test('a rebuilt home preloads the candy continuation alongside the saved seat, without a second daily start', async () => {
  for (const restore of ['seat-1601', 'seat-1604']) {
    let seatReady, chatReady, loaded = 0;
    const visit = shortMeeting({
      restore,
      prepareSeat: () => new Promise(resolve => { seatReady = resolve; }),
      prepareAfterChat: win => new Promise(resolve => {
        loaded++;
        chatReady = () => {
          win.addEventListener(candyChat, event => event.preventDefault());
          resolve();
        };
      }),
    });
    const together = await waitFor(() => !!seatReady && !!chatReady, 500);
    seatReady?.();
    chatReady?.();
    const f = await visit;
    assert.ok(together, 'both loaders must start before either resolves');
    assert.equal(loaded, 1);
    assert.deepEqual(f.clips, [], 'the saved question must not be spoken twice');
    if (restore === 'seat-1601') {
      f.submit('A');
      assert.ok(await f.hiding());
    }
    f.submit('B');
    assert.ok(await waitFor(() => !f.session()));
    assert.deepEqual(f.clips, restore === 'seat-1601' ? [1602, 1604, 1606] : [1606]);
    assertCandyChat(f, 'ear', true);
  }
});

test('a failed optional chat preload cannot block a restored candy reveal', async () => {
  for (const fail of [() => { throw Error('optional load failed'); }, () => Promise.reject(Error('unavailable'))]) {
    let tried = 0;
    const f = await shortMeeting({restore:'seat-1604', prepareAfterChat() { tried++; return fail(); }});
    assert.equal(tried, 1);
    f.submit('A');
    assert.ok(await waitFor(() => !f.session()));
    assert.deepEqual(f.clips, [1605]);
    assertCandyChat(f, 'cushion');
  }
});

test('replay, forced previews and restored previews do not start ordinary candy chat', async () => {
  const f = await shortMeeting({replay:true, expectPrompt:false});
  assert.equal(f.session(), null);
  assert.deepEqual(f.calls, []);
  assert.ok(await f.page.newUserIcebreaker.start(1));
  f.submit('A');
  assert.ok(await f.hiding());
  let preloads = 0;
  const restored = await shortMeeting({restore:'seat-1604', prior:f.session().sessionId, prepareAfterChat() { preloads++; }});
  assert.equal(preloads, 0, 'a preview must not load the live handoff');
  for (const visit of [f, restored]) {
    visit.submit('A');
    assert.ok(await waitFor(() => !visit.session()));
    assert.deepEqual(offers(visit), []);
    assert.ok(visit.bridge.includes('icebreaker_galgame_handoff'));
  }
});

test('an unconfirmed seat exit releases the local wait without a completion or handoff', async () => {
  const f = await shortMeeting({stateUnavailable:true, request(route) {
    if (route === 'route/end') return {ok:false};
  }});
  const scene = onlyScene(f);
  f.submit('A');
  assert.ok(await f.hiding());
  f.submit('B');
  assert.ok(await waitFor(() => !f.session()));
  endedOnce(f, scene);
  const record = f.page.NekoNewUserIcebreakerState.readStore().days['1'];
  assert.equal(record.completed, false);
  assert.equal(record.seatInterrupted, true);
  const ends = () => f.calls.filter(c => c.route === 'route/end').map(c => c.body);
  assert.ok(await waitFor(() => ends().length === 2));
  assert.deepEqual(ends().map(e => [e.session_id, e.reason]), [
    [record.sessionId, 'icebreaker_handoff'], [record.sessionId, 'icebreaker_seat_interrupted'],
  ]);
  assert.deepEqual(f.events.filter(e => e.type === 'neko:new-user-icebreaker-ended').map(e => e.detail.reason), ['interrupted']);
  assert.equal(f.events.some(e => e.type === 'neko:icebreaker-galgame-handoff'), false);
  assert.deepEqual(offers(f), []);
});

test('an inactive state alone cannot replace a failed end receipt for ordinary chat', async () => {
  for (const result of [{ok:false}, {ok:true, skipped:'stale_session'}]) {
    const f = await shortMeeting({restore:'seat-1604',
      request(route) { if (route === 'route/end') return result; }});
    f.submit('B');
    assert.ok(await waitFor(() => !f.session()));
    assert.deepEqual(offers(f), []);
  }
});

test('rebuilding while a chosen hiding ending awaits its receipt never reopens the question', async () => {
  for (const typed of [false, true]) {
    let ack;
    const f = await shortMeeting({restore:'seat-1604', decisions:[{action:'choose', choice:'B'}],
      request(route) { if (route === 'route/end') return new Promise(resolve => { ack = resolve; }); }});
    f.submit(typed ? '藏在耳朵后面' : 'A', typed);
    assert.ok(await waitFor(() => ack));
    assert.equal(f.session().nodeId, 'seat-1604');
    f.emit('pagehide');
    ack({ok:true});
    await assertSeatDoesNotResume(f);
    const record = f.page.NekoNewUserIcebreakerState.readStore().days['1'];
    assert.equal(record.seatInterrupted, true);
    assert.equal(record.completed, false);
    assert.equal(f.calls.filter(c => c.route === 'route/end').length, 1);
    assert.deepEqual(offers(f), []);
    assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
  }
});

test('reset, voice and a character switch retire pending candy handoffs before a late end receipt', async () => {
  for (const type of ['neko:new-user-icebreaker-reset', 'neko:voice-session-started', 'neko-character-switch-settled']) {
    let ack;
    const f = await shortMeeting({restore:'seat-1604',
      request(route) { if (route === 'route/end') return new Promise(resolve => { ack = resolve; }); }});
    f.submit('A');
    assert.ok(await waitFor(() => ack));
    if (type === 'neko-character-switch-settled') f.page.lanlan_config.lanlan_name = 'Other';
    f.emit(type);
    ack({ok:true});
    await new Promise(resolve => setTimeout(resolve, 15));
    assert.equal(f.session(), null);
    assert.deepEqual(offers(f), []);
    assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
  }
});

test('an unfinished live voice cannot claim the conversation when the watchdog releases the stage', async () => {
  const f = await shortMeeting({restore:'seat-1604',
    decisions:[{action:'release', topic_state:'on_topic', reply:'糖就藏在袖子里！'}],
    request(route) { if (route === 'speak') return {ok:true, audio_sent:true, speech_id:'late'}; }});
  const timer = f.page.setTimeout;
  let expire;
  f.page.setTimeout = (fn, ms) => {
    if (ms === 12000) { expire = fn; return 1; }
    return timer(fn, ms);
  };
  f.submit('（把糖藏进袖子里）', true);
  assert.ok(await waitFor(() => expire && f.calls.some(c => c.route === 'speak')));
  expire();
  assert.ok(await waitFor(() => !f.session()));
  f.emit('neko-speech-playback-state', {speechId:'late', active:false, ended:true, reason:'speech_end'});
  assert.deepEqual(offers(f), []);
  assert.ok(f.bridge.includes('icebreaker_galgame_handoff'));
});

test('an aborted final recording never offers a conversation', async () => {
  const f = await shortMeeting({restore:'seat-1604', play: () => false});
  f.submit('B');
  assert.ok(await waitFor(() => !f.session()));
  assert.deepEqual(f.clips, [1606]);
  assert.deepEqual(offers(f), []);
  assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
});

test('a failed clarification bubble restores the question instead of stranding a waiting draft', async () => {
  const f = await shortMeeting({decisions: [{action: 'respond_and_keep_options', reply: '慢慢藏。'}]});
  f.submit('B');
  assert.ok(await f.hiding());
  f.page.reactChatWindowHost.appendMessage = async m => m.role === 'user' ? m : null;
  f.submit('等一下，还没藏好', true);
  assert.ok(await waitFor(() => !f.session()?.freeTextInFlight));
  assert.equal(f.prompts.at(-1).seatStage, 'question');
  assert.equal(f.prompts.at(-1).day1SeatHint, 'hide');
  assert.deepEqual(f.clips, [1601, 1603, 1604]);
  assert.equal(currentSkip(f)(), true);
});

test('a takeover reported by the player leaves the next line unspoken', async () => {
  const f = await shortMeeting({play(id) { return id !== 1603; }});
  f.submit('B');
  assert.ok(await waitFor(() => !f.session()));
  assert.deepEqual(f.clips, [1601, 1603]);
  assert.deepEqual(f.prompts.map(p => p.seatStage), ['question', 'question', 'waiting']);
  assert.equal(f.calls.filter(c => c.route === 'route/end').length, 1);
  assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay('1'), false);
});

test('a rebuild before the first choice receipt keeps the original seat question', async () => {
  let confirm;
  const f = await shortMeeting({desktop:true, request(route) {
    if (route === 'choice') return new Promise(resolve => { confirm = resolve; });
  }});
  f.submit('A');
  assert.ok(await waitFor(() => confirm));
  f.emit('pagehide');
  confirm({ok:true});
  await new Promise(resolve => setImmediate(resolve));
  const stored = f.page.localStorage.getItem('neko.new_user_icebreaker.v1');
  const next = await shortMeeting({restore:true, stored});
  assert.equal(next.session().nodeId, 'seat-1601');
  assert.deepEqual(next.clips, []);
  assert.equal(currentSkip(next)(), true);
});

test('rebuilding after the hiding bubble but before its context receipt retries the same line only', async () => {
  const acks = [], messages = [], requests = [];
  function request(route, body) {
    if (route === 'context' && body.event.node_id === 'seat-1604') {
      requests.push(body);
      return new Promise(resolve => acks.push(resolve));
    }
  }
  let f = await shortMeeting({desktop:true, request});
  f.submit('A');
  for (let count = 1; count <= 3; count++) {
    assert.ok(await waitFor(() => acks.length === count));
    messages.push(f.messages.find(m => m.icebreaker?.seatClip === 1604));
    if (count === 3) break;
    f.emit('pagehide');
    const stored = f.page.localStorage.getItem('neko.new_user_icebreaker.v1');
    f = await shortMeeting({restore:true, stored, request, waitForOpening:false});
  }
  for (const ack of acks.reverse()) ack({ok:true});
  assert.ok(await waitFor(() => f.prompts.at(-1)?.day1SeatHint === 'hide'));
  assert.equal(new Set(requests.map(r => r.session_id)).size, 3);
  assert.equal(new Set(messages.map(m => m.id)).size, 1);
  assert.match(messages[0].id, /^icebreaker-assistant-/);
  assert.ok(requests.every(r => r.request_id && r.request_id === messages[0].id));
  assert.deepEqual(f.clips, [1604]);
  assert.equal(f.prompts.at(-1).day1SeatHint, 'hide');
  const fresh = await shortMeeting({desktop:true});
  fresh.submit('A');
  assert.ok(await fresh.hiding());
  assert.notEqual(fresh.messages.find(m => m.icebreaker?.seatClip === 1604).id, messages[0].id);
  assert.equal(currentSkip(fresh)(), true);
  assert.equal(currentSkip(f)(), true);
});

test('a rebuild during the first recorded reaction delivers only the unanswered hiding question', async () => {
  for (const typed of [false, true]) {
    let reaction;
    const f = await shortMeeting({desktop:true, decisions:[{action:'choose', choice:'B'}], play(id, {signal}) {
      if (id !== 1602 && id !== 1603) return true;
      reaction = signal;
      return new Promise(resolve => signal.addEventListener('abort', () => resolve(false)));
    }});
    f.submit(typed ? '你先坐吧' : 'A', typed);
    assert.ok(await waitFor(() => reaction));
    f.emit('pagehide');
    assert.ok(reaction.aborted);
    const saved = () => f.page.localStorage.getItem('neko.new_user_icebreaker.v1');
    const next = await shortMeeting({restore:true, stored:saved()});
    assert.equal(next.session().nodeId, 'seat-1604');
    assert.deepEqual(next.clips, [1604]);
    assert.equal(next.messages.filter(m => m.icebreaker?.seatClip === 1604).length, 1);
    assert.equal(next.prompts.at(-1).day1SeatHint, 'hide');
    assert.ok(!next.calls.some(c => c.route === 'choice'));
    next.emit('pagehide');
    const last = await shortMeeting({restore:true, stored:next.page.localStorage.getItem('neko.new_user_icebreaker.v1')});
    assert.equal(last.session().nodeId, 'seat-1604');
    assert.deepEqual(last.clips, []);
    assert.equal(currentSkip(last)(), true);
  }
});

test('reset during the reaction aborts playback before the hiding question', async () => {
  let reaction;
  const f = await shortMeeting({play(id, {signal}) {
    if (id !== 1602) return true;
    reaction = signal;
    return new Promise(resolve => signal.addEventListener('abort', () => resolve(false)));
  }});
  f.submit('A');
  assert.ok(await waitFor(() => reaction));
  f.emit('neko:new-user-icebreaker-reset', {});
  assert.ok(await waitFor(() => !f.session()));
  assert.equal(reaction.aborted, true);
  assert.deepEqual(offers(f), []);
  assert.deepEqual(f.clips, [1601, 1602]);
  assert.deepEqual(f.prompts.map(p => p.seatStage), ['question', 'question', 'waiting']);
});


function sceneSignals(f, phase) {
  return f.events.filter(e => e.type === 'neko:yui15-seat-' + phase).map(e => {
    assert.deepEqual(Object.keys(e.detail), phase === 'start' ? ['signal', 'clip', 'skip'] : ['signal']);
    if (phase === 'start') assert.ok([1601, 1604].includes(e.detail.clip));
    return e.detail.signal;
  });
}

function onlyScene(f) {
  const starts = sceneSignals(f, 'start');
  assert.equal(starts.length, 1);
  assert.equal(starts[0].aborted, false);
  assert.deepEqual(sceneSignals(f, 'end'), []);
  return starts[0];
}

function endedOnce(f, signal) {
  assert.equal(signal.aborted, true);
  const ends = sceneSignals(f, 'end');
  assert.equal(ends.length, 1);
  assert.equal(ends[0], signal);
}

test('one local game covers both questions, early answers, the pauses and the last voice', async () => {
  let finish;
  const clips = [];
  const f = await shortMeeting({
    desktop: true, decisions: [{action: 'choose', choice: 'B'}],
    play(id, {signal}) {
      clips.push(signal);
      if (id === 1606) return new Promise(resolve => { finish = resolve; });
      if (id === 1601 || id === 1604) return new Promise(resolve => {
        signal.addEventListener('abort', () => resolve(false));
      });
      return true;
    },
  });
  const scene = onlyScene(f);
  let aborts = 0;
  scene.addEventListener('abort', () => aborts++);
  assert.equal(f.clips[0], 1601);
  f.submit('B');
  assert.ok(await f.hiding());
  assert.equal(clips[0].aborted, true);
  assert.equal(onlyScene(f), scene);
  f.submit('藏在耳朵后面了', true);
  assert.ok(await waitFor(() => finish));
  assert.equal(clips[2].aborted, true);
  assert.ok(clips.every(signal => signal !== scene));
  assert.equal(onlyScene(f), scene);
  finish(true);
  assert.ok(await waitFor(() => !f.session()));
  endedOnce(f, scene);
  assert.equal(aborts, 1);
  assert.deepEqual(f.clips, [1601, 1603, 1604, 1606]);
  assert.ok(!f.bridge.some(action => action?.includes('yui15-seat')));
  assert.ok(!JSON.stringify(f.page.NekoNewUserIcebreakerState.readStore()).includes('signal'));
});

test('a restored scene keeps its stage through a clarification and yields before ordinary speech', async () => {
  let scene, releasedBeforeSpeech;
  const f = await shortMeeting({
    restore: 'seat-1604',
    decisions: [{action: 'respond_and_keep_options', reply: '等你藏好了我再找。'}, {action: 'release', reply: '好啊。'}],
    request(route, body) {
      if (route === 'context' && body.event.fallback === 'release') releasedBeforeSpeech = scene.aborted;
    },
  });
  scene = onlyScene(f);
  f.submit('这是什么？', true);
  assert.ok(await waitFor(() => f.prompts.length === 3 && !f.session().freeTextInFlight));
  assert.equal(onlyScene(f), scene);
  f.submit('说点别的吧', true);
  assert.ok(await waitFor(() => !f.session()));
  assert.equal(releasedBeforeSpeech, true);
  endedOnce(f, scene);
  assert.deepEqual(f.clips, []);
});

test('idle game exits once for reset, takeover, leaving the page or switching character', async () => {
  for (const [type, props] of [
    ['neko:new-user-icebreaker-reset'], ['neko:voice-session-started'], ['neko:tutorial-started'],
    ['neko-assistant-turn-start'], ['neko-character-switch-settled', {appState: {lanlan_name: 'Other'}}],
    ['neko:action-scope-changed', {nekoTerminalControl: {isReadonly: () => true}}],
    ['neko:theater-stage', {nekoTheaterRuntime: {isActive: () => true}}],
    ['pagehide'], ['beforeunload'], ['unload'],
  ]) {
    const f = await shortMeeting();
    const scene = onlyScene(f);
    const captions = () => f.events.filter(e => e.type === 'neko:yui15-seat-cue').map(e => e.detail);
    assert.equal(captions().at(-1).waiting, true);
    f.emit('neko-assistant-turn-start', {source: 'new_user_icebreaker'});
    assert.equal(scene.aborted, false);
    Object.assign(f.page, props);
    f.emit(type, {source: 'chat'});
    assert.equal(scene.aborted, true, type);
    f.emit('pagehide');
    f.emit('unload');
    endedOnce(f, scene);
    assert.equal(captions().at(-1).index, -1, type);
    assert.equal(captions().filter(c => c.index === -1).length, 1, type);
  }
});

test('a stale route or a player rejection clears the scene without waiting for another message', async () => {
  for (const failure of [
    {request: route => route === 'choice' && {ok: true, skipped: 'stale_session', reason: 'session_id_mismatch'}},
    {play: id => id !== 1602},
  ]) {
    const f = await shortMeeting(failure);
    const scene = onlyScene(f);
    f.submit('A');
    assert.ok(await waitFor(() => !f.session()));
    endedOnce(f, scene);
  }
});

test('a replaced scene cannot cancel its successor or reopen after reset during route start', async () => {
  let hold = false, ack;
  const f = await shortMeeting({
    request(route) {
      if (hold && route === 'route/start') return new Promise(resolve => { ack = resolve; });
    },
  });
  const old = onlyScene(f);
  assert.ok(await f.page.newUserIcebreaker.start(1));
  endedOnce(f, old);
  const current = sceneSignals(f, 'start')[1];
  assert.notEqual(current, old);
  assert.equal(current.aborted, false);
  hold = true;
  const pending = f.page.newUserIcebreaker.start(1);
  assert.ok(await waitFor(() => ack));
  f.emit('neko:new-user-icebreaker-reset', {});
  ack({ok: true});
  assert.equal(await pending, false);
  assert.equal(current.aborted, true);
  assert.equal(sceneSignals(f, 'start').length, 2);
  assert.equal(sceneSignals(f, 'end')[1], current);
  assert.equal(f.session(), null);
});

function currentSkip(f) {
  return f.events.filter(event => event.type === 'neko:yui15-seat-start').at(-1).detail.skip;
}

test('skip during any game line is silent, single-use, and drops the live clip and prompt', async () => {
  for (const target of [1601, 1602, 1603, 1604, 1605, 1606]) {
    let clip;
    const f = await shortMeeting({play(id, {signal}) {
      if (id !== target) return true;
      clip = signal;
      return new Promise(resolve => signal.addEventListener('abort', () => resolve(false)));
    }});
    if (target !== 1601) f.submit(target === 1603 ? 'B' : 'A');
    if (target >= 1605) {
      assert.ok(await f.hiding());
      f.submit(target === 1606 ? 'B' : 'A');
    }
    assert.ok(await waitFor(() => clip), target);
    const scene = onlyScene(f), skip = currentSkip(f);
    const messages = f.messages.length, calls = f.calls.length, prompts = f.prompts.length;
    const state = f.page.NekoNewUserIcebreakerState.readStore();
    let reentered;
    scene.addEventListener('abort', () => { reentered = skip(); });
    assert.equal(skip(), true);
    assert.equal(reentered, false);
    assert.equal(skip(), false);
    assert.equal(clip.aborted, true);
    assert.equal(f.session(), null);
    endedOnce(f, scene);
    assert.equal(f.bridge.at(-1), 'icebreaker_clear_choice_prompt');
    assert.ok(await waitFor(() => f.calls.some(c => c.route === 'route/end')));
    assert.deepEqual(f.calls.slice(calls).map(c => [c.route, c.body.reason]), [['route/end', 'icebreaker_seat_skipped']]);
    assert.equal(f.clips.at(-1), target);
    assert.equal(f.messages.length, messages);
    assert.equal(f.prompts.length, prompts);
    assert.deepEqual(offers(f), []);
    assert.equal(f.events.some(e => e.type === 'neko:icebreaker-galgame-handoff' || e.type === 'neko:new-user-icebreaker-ended'), false);
    state.days['1'].seatSkipped = true;
    assert.deepEqual(f.page.NekoNewUserIcebreakerState.readStore(), state);
    assert.equal(f.page.NekoNewUserIcebreakerState.hasCompletedDay('1'), false);
  }
});

test('managed reload rebinds only the saved seat prompt to a fresh owner', async () => {
  for (const node of ['seat-1601', 'seat-1604']) {
    const f = await shortMeeting({restore: node});
    const session = f.session();
    assert.notEqual(session.sessionId, 'icebreaker-day1-candy-prior');
    assert.match(session.sessionId, /^icebreaker-day1-candy-/);
    assert.equal(session.nodeId, node);
    assert.equal(session.lanlanName, 'Neko');
    assert.equal(f.prompts.length, 1);
    assert.equal(f.prompts[0].sessionId, session.sessionId);
    assert.equal(f.prompts[0].day1SeatHint, node === 'seat-1604' ? 'hide' : undefined);
    assert.equal(f.prompts[0].options.length, 2);
    assert.deepEqual(f.clips, []);
    const scene = onlyScene(f);
    f.emit('neko:icebreaker-choice-selected', {sessionId: 'icebreaker-day1-candy-prior', choice: 'A'});
    assert.equal(f.session().sessionId, session.sessionId);
    assert.equal(f.session().choiceInFlight, undefined);
    assert.equal(onlyScene(f), scene);
    assert.equal(currentSkip(f)(), true);
    endedOnce(f, scene);
  }
});

test('a retired naming session never restores as a hiding prompt or closes another route', async () => {
  for (const owner of ['prior', 'another', '']) {
    const f = await shortMeeting({restore: 'seat-1604', prior: 'prior', owner, expectPrompt: false});
    assert.equal(f.session(), null);
    assert.deepEqual(f.clips, []);
    assert.deepEqual(f.messages, []);
    assert.deepEqual(f.prompts, []);
    assert.deepEqual(f.calls.map(c => [c.route, c.body.session_id]), owner === 'prior' ? [['route/end', 'prior']] : []);
    assert.ok(!f.bridge.includes('icebreaker_galgame_handoff'));
    if (owner === 'another') assert.deepEqual(f.bridge, []);
  }
});

test('stale option labels and a legacy name result cannot select a hiding place', async () => {
  const f = await shortMeeting({restore: 'seat-1604',
    decisions: [{action: 'choose', choice: 'A', seat_name: '旧座位'}]});
  f.emit('neko:icebreaker-choice-selected', {
    sessionId: f.session().sessionId, choice: 'A', option: {label: '旧座位'},
  });
  assert.deepEqual(f.messages, []);
  f.submit('旧座位', true);
  assert.ok(await waitFor(() => !f.session()?.freeTextInFlight));
  assert.deepEqual(f.clips, []);
  assert.equal(f.prompts.at(-1).seatStage, 'question');
  // The invalid legacy choice can only trigger the local clarification.
  const fallback = require('../../static/tutorial/icebreaker/locales/zh-CN.json')['seat.fallback.redirect'];
  assert.deepEqual(f.calls.map(c => c.route), ['route/start', 'free-text/interpret', 'context', 'speak']);
  assert.equal(f.calls[2].body.text, fallback);
  assert.equal(f.calls[3].body.line, fallback);
  assert.equal(f.messages.at(-1).blocks[0].text, fallback);
  assert.equal(currentSkip(f)(), true);
});

test('skipping an idle question blocks automatic restoration but an explicit new start owns a new button', async () => {
  const f = await shortMeeting({desktop: true});
  const skip = currentSkip(f);
  assert.equal(skip(), true);
  assert.equal(await f.page.newUserIcebreaker.startFromEndState({
    day: 1, ended: true, outcome: 'complete', endedAt: Date.now(),
  }), false);
  const stored = f.page.localStorage.getItem('neko.new_user_icebreaker.v1');
  const calls = [];
  const reload = loadIcebreaker({
    setup(page) {
      page.__NEKO_MULTI_WINDOW__ = page.__NEKO_MANAGED_WINDOW_REBUILD__ = true;
      page.localStorage.setItem('neko.new_user_icebreaker.v1', stored);
    },
    fetchImpl: async url => { calls.push(url); return {ok: false}; },
  });
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(calls, []);
  assert.equal(reload.windowObj.newUserIcebreaker.getActiveSession(), null);
  assert.ok(await f.page.newUserIcebreaker.start(1));
  assert.equal(skip(), false);
  assert.ok(f.session());
  assert.equal(f.page.NekoNewUserIcebreakerState.readStore().days['1'].seatSkipped, undefined);
  assert.equal(currentSkip(f)(), true);
  assert.equal(sceneSignals(f, 'end').length, 2);
});

test('an explicit seat interruption releases the stored wait, while a page rebuild can resume', async () => {
  for (const type of ['neko:voice-session-started', 'neko:theater-before-draft', 'pagehide']) {
    const f = await shortMeeting({desktop: true});
    f.emit(type);
    const record = () => f.page.NekoNewUserIcebreakerState.readStore().days['1'];
    assert.equal(record().seatInterrupted, type === 'pagehide' ? undefined : true);
    assert.equal(record().completed, false);
    assert.equal(record().seatSkipped, undefined);
    if (type === 'pagehide') continue;
    await assertSeatDoesNotResume(f);
    assert.ok(await f.page.newUserIcebreaker.start(1));
    assert.equal(record().seatInterrupted, undefined);
    assert.equal(currentSkip(f)(), true);
  }
});

test('skip never overwrites a completed or replaced seat record, another day, or preferences', async () => {
  for (const patch of [{sessionId: 'newer'}, {completed: true}, {lanlanName: 'Other'}, {nodeId: '1A'}]) {
    const f = await shortMeeting();
    const store = f.page.NekoNewUserIcebreakerState.readStore();
    Object.assign(store.days['1'], patch);
    store.days['2'] = {started: true, completed: true};
    store.preferences = {selected: 'B'};
    f.page.localStorage.setItem('neko.new_user_icebreaker.v1', JSON.stringify(store));
    assert.equal(currentSkip(f)(), true);
    assert.deepEqual(f.page.NekoNewUserIcebreakerState.readStore(), store);
    const interrupted = await shortMeeting();
    interrupted.page.localStorage.setItem('neko.new_user_icebreaker.v1', JSON.stringify(store));
    interrupted.emit('neko:voice-session-started');
    assert.deepEqual(interrupted.page.NekoNewUserIcebreakerState.readStore(), store);
  }
});

test('a switch during the opening message retires its stored seat without completing the day', async () => {
  const appState = {};
  const f = await shortMeeting({appState, expectPrompt:false, request(route, body) {
    if (route === 'context' && body.role === 'assistant') appState.isSwitchingCatgirl = true;
  }});
  assert.ok(await waitFor(() => f.calls.some(c => c.route === 'route/end')));
  const record = f.page.NekoNewUserIcebreakerState.readStore().days['1'];
  assert.equal(record.seatInterrupted, true);
  assert.equal(record.completed, false);
  assert.equal(f.session(), null);
  assert.deepEqual(f.clips, []);
  assert.equal(f.page.NekoNewUserIcebreakerState.isPeriodActive(), false);
});

function startPetSwitch(f) {
  f.page.appState = {isSwitchingCatgirl:true};
  f.page.appCharacter = {waitForSwitchSettlement: () => new Promise(resolve => {
    f.page.addEventListener('neko-character-switch-settled', () => resolve(true));
  })};
  return (commit = false) => {
    if (commit) f.page.lanlan_config.lanlan_name = 'Other';
    f.page.appState.isSwitchingCatgirl = false;
    f.emit('neko-character-switch-settled');
  };
}

for (const clip of [1601, 1604]) {
  for (const commit of [false, true]) {
    test('seat question ' + clip + ' being appended waits for switch ' + (commit ? 'commit' : 'rollback'), async () => {
      let acknowledge;
      const f = await shortMeeting({desktop:clip === 1604, waitForOpening:false, request(route, body) {
        if (route === 'context' && body.role === 'assistant' && body.event.node_id === 'seat-' + clip) {
          return new Promise(resolve => { acknowledge = resolve; });
        }
      }});
      if (clip === 1604) {
        assert.ok(await waitFor(() => f.prompts.at(-1)?.seatStage === 'question'));
        f.submit('A');
      }
      assert.ok(await waitFor(() => acknowledge));
      const id = f.session().sessionId;
      const settle = startPetSwitch(f);
      acknowledge({ok:true});
      assert.ok(await waitFor(() => f.page.NekoNewUserIcebreakerState.readStore().days?.['1']?.nodeId === 'seat-' + clip));
      assert.equal(f.session()?.sessionId, id);
      assert.equal(f.clips.includes(clip), false);
      assert.equal(f.calls.some(c => c.route === 'route/end'), false);
      settle(commit);
      if (commit) {
        assert.ok(await waitFor(() => f.calls.some(c => c.route === 'route/end')));
        assert.equal(f.session(), null);
        assert.equal(f.page.NekoNewUserIcebreakerState.readStore().days['1'].seatInterrupted, true);
        assert.equal(f.clips.includes(clip), false);
      } else {
        assert.ok(await waitFor(() => f.prompts.at(-1)?.seatStage === 'question' && f.clips.includes(clip)));
        assert.equal(f.session()?.sessionId, id);
        assert.equal(f.session()?.nodeId, 'seat-' + clip);
        assert.equal(f.prompts.at(-1).options.length, 2);
        assert.equal(f.clips.filter(c => c === clip).length, 1);
        assert.equal(f.messages.filter(m => m.icebreaker?.seatClip === clip).length, 1);
        assert.equal(currentSkip(f)(), true);
      }
    });
  }
}

for (const action of ['choose', 'release']) {
  for (const commit of [false, true]) {
    test('seat decision ' + action + ' waits for a switch ' + (commit ? 'commit' : 'rollback'), async () => {
      let respond;
      const f = await shortMeeting({restore:'seat-1604', request(route) {
        if (route === 'free-text/interpret') return new Promise(resolve => { respond = resolve; });
      }});
      f.submit('我藏好啦', true);
      assert.ok(await waitFor(() => respond));
      const settle = startPetSwitch(f);
      respond({ok:true, action, choice:action === 'choose' ? 'B' : '', reply:'找到了！'});
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(f.session()?.freeTextInFlight, true);
      assert.deepEqual(f.clips, []);
      assert.equal(f.messages.some(m => m.role === 'assistant'), false);
      settle(commit);
      assert.ok(await waitFor(() => !f.session() && f.calls.some(c => c.route === 'route/end')));
      const expected = action === 'choose' ? 'icebreaker_handoff' : 'icebreaker_free_text_release';
      assert.deepEqual(f.calls.filter(c => c.route === 'route/end').map(c => [c.body.lanlan_name, c.body.reason]),
        [['Neko', commit ? 'icebreaker_seat_interrupted' : expected]]);
      assert.deepEqual(f.clips, !commit && action === 'choose' ? [1606] : []);
      assert.equal(f.messages.filter(m => m.role === 'assistant').length, commit ? 0 : 1);
    });
  }
}

test('a recorded seat choice survives switch rollback without asking for a second choice', async () => {
  let respond;
  const f = await shortMeeting({request(route) {
    if (route === 'choice') return new Promise(resolve => { respond = resolve; });
  }});
  f.submit('A');
  assert.ok(await waitFor(() => respond));
  const settle = startPetSwitch(f);
  respond({ok:true});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.session()?.choiceInFlight, true);
  settle();
  assert.ok(await f.hiding());
  assert.deepEqual(f.clips, [1601, 1602, 1604]);
  assert.deepEqual(f.calls.filter(c => c.route === 'choice').map(c => c.body.choice), ['A']);
  assert.equal(currentSkip(f)(), true);
});

test('only the original chat gets its rejected seat draft id back after a pet switch rollback', async () => {
  for (const commit of [true, false]) {
    const f = await shortMeeting({restore:'seat-1604'});
    const settle = startPetSwitch(f);
    const count = f.prompts.length;
    f.emit('neko:icebreaker-free-text-submitted', {sessionId:f.session().sessionId, text:'藏好了', requestId:'r1'});
    assert.equal(f.prompts.length, count);
    settle(commit);
    assert.deepEqual(f.prompts.filter(p => p.retryRequestId).map(p => p.retryRequestId), commit ? [] : ['r1']);
    assert.equal(JSON.stringify(f.prompts).includes('藏好了'), false);
    assert.equal(f.calls.some(c => c.route === 'free-text/interpret'), false);
    if (!commit) assert.equal(currentSkip(f)(), true);
  }
});

for (const pending of ['free-text/interpret', 'context']) {
  test('a rolled-back character switch during ' + pending + ' releases the waiting seat', async () => {
    let respond;
    const release = {ok:true, action:'release', reply:'好，我们聊聊。'};
    const f = await shortMeeting({restore:'seat-1604', decisions:[release],
      request(route) {
        if (route === pending) return new Promise(resolve => { respond = resolve; });
      }});
    const scene = onlyScene(f);
    f.submit('我们聊点别的吧。', true);
    assert.ok(await waitFor(() => respond));
    assert.equal(f.prompts.at(-1).seatStage, 'waiting');
    f.page.appState = {isSwitchingCatgirl:true};
    respond(pending === 'context' ? {ok:true} : release);
    assert.ok(await waitFor(() => !f.session()?.freeTextInFlight));
    f.page.appState.isSwitchingCatgirl = false;
    f.emit('neko-character-switch-settled');
    assert.equal(f.session(), null);
    endedOnce(f, scene);
    assert.equal(f.bridge.at(-1), 'icebreaker_clear_choice_prompt');
    assert.deepEqual(f.calls.filter(c => c.route === 'route/end').map(c => c.body.reason),
      ['icebreaker_seat_interrupted']);
    assert.deepEqual(f.calls.filter(c => c.route === 'context').map(c => c.body.role),
      pending === 'context' ? ['user'] : []);
    assert.deepEqual(offers(f), []);
    assert.equal(f.page.NekoNewUserIcebreakerState.isPeriodActive(), false);
  });
}

test('a failed switch restores the local seat question when the answer was acknowledged during the switch', async () => {
  let acknowledge;
  const f = await shortMeeting({request(route, body) {
    if (!acknowledge && route === 'context' && body.role === 'user') {
      return new Promise(resolve => { acknowledge = resolve; });
    }
  }});
  const id = f.session().sessionId;
  f.submit('A');
  assert.ok(await waitFor(() => acknowledge));
  f.page.appState = {isSwitchingCatgirl: true};
  acknowledge({ok:true});
  assert.ok(await waitFor(() => !f.session()?.choiceInFlight));
  assert.equal(f.setPromptCalls.at(-1).seatStage, 'waiting');
  f.page.appState.isSwitchingCatgirl = false;
  f.emit('neko-character-switch-settled');
  assert.ok(await waitFor(() => f.setPromptCalls.at(-1)?.seatStage === 'question'));
  assert.equal(f.setPromptCalls.at(-1).sessionId, id);
  assert.equal(f.setPromptCalls.at(-1).options.length, 2);
  assert.deepEqual(f.clips, [1601]);
  f.submit('B');
  assert.ok(await f.hiding());
  assert.deepEqual(f.calls.filter(c => c.route === 'choice').map(c => c.body.choice), ['B']);
  assert.equal(currentSkip(f)(), true);
});

for (const free of [false, true]) {
  test('switch rollback rebinds a seat ' + (free ? 'typed reply' : 'choice') + ' submitted during the switch', async () => {
    const f = await shortMeeting();
    if (free) {
      f.submit('A');
      assert.ok(await f.hiding());
    }
    const id = f.session().sessionId;
    const before = f.setPromptCalls.length;
    const requests = f.calls.length;
    const clips = f.clips.slice();
    f.page.appState = {isSwitchingCatgirl:true};
    f.submit(free ? '你好' : 'A', free);
    f.page.appState.isSwitchingCatgirl = false;
    f.emit('neko-character-switch-settled');
    assert.ok(await waitFor(() => f.setPromptCalls.length > before));
    const prompt = f.setPromptCalls.at(-1);
    assert.equal(prompt.sessionId, id);
    assert.equal(prompt.seatStage, 'question');
    assert.equal(prompt.options.length, 2);
    if (free) assert.equal(prompt.day1SeatHint, 'hide');
    assert.equal(f.calls.length, requests);
    assert.deepEqual(f.clips, clips);
    assert.equal(currentSkip(f)(), true);
  });
}

for (const switched of [false, true]) {
  test('a pending seat clarification follows the original character on switch ' + (switched ? 'commit' : 'rollback'), async () => {
    let respond;
    const f = await shortMeeting({restore:'seat-1601', request(route) {
      if (route === 'free-text/interpret') return new Promise(resolve => { respond = resolve; });
    }});
    const id = f.session().sessionId;
    const reply = '我往边上挪一点？';
    f.submit('沙发上还有空位吗？', true);
    assert.ok(await waitFor(() => respond));
    const settle = startPetSwitch(f);
    respond({ok:true, action:'respond_and_keep_options', reply});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(f.session()?.sessionId, id);
    assert.equal(f.prompts.at(-1).seatStage, 'waiting');
    assert.equal(f.messages.some(m => m.role === 'assistant'), false);
    settle(switched);
    await new Promise(resolve => setImmediate(resolve));
    if (switched) {
      assert.equal(f.session(), null);
      assert.equal(f.messages.some(m => m.role === 'assistant'), false);
      assert.equal(f.bridge.at(-1), 'icebreaker_clear_choice_prompt');
    } else {
      assert.equal(f.session()?.sessionId, id);
      assert.equal(f.prompts.at(-1).seatStage, 'question');
      assert.equal(f.prompts.at(-1).options.length, 2);
      assert.equal(f.messages.at(-1).blocks[0].text, reply);
      assert.equal(currentSkip(f)(), true);
    }
  });
}

test('a late release context receipt cannot deliver a farewell into a replacement seat', async () => {
  let finishContext;
  const f = await shortMeeting({restore:'seat-1604', decisions:[{action:'release',reply:'好，我们聊聊。'}],
    request(route, body) {
      if (route === 'context' && body.role === 'user') return new Promise(resolve => { finishContext = resolve; });
    }});
  const previous = f.session().sessionId;
  f.submit('可以聊聊吗？', true);
  assert.ok(await waitFor(() => finishContext));
  assert.equal(currentSkip(f)(), true);
  const replacement = f.page.newUserIcebreaker.start(1);
  assert.ok(await waitFor(() => f.session()?.nodeId === 'seat-1601'));
  finishContext({ok:true});
  assert.ok(await replacement);
  const contexts = f.calls.filter(c => c.route === 'context').map(c => c.body);
  assert.deepEqual(contexts.map(b => [b.session_id, b.role]), [
    [previous, 'user'], [f.session().sessionId, 'assistant'],
  ]);
  assert.ok(!f.messages.some(m => m.blocks?.[0]?.text === '好，我们聊聊。'));
  assert.equal(currentSkip(f)(), true);
});

test('a late action interpretation cannot play a reveal or reopen options after skip', async () => {
  let resolveAction;
  const f = await shortMeeting({restore: 'seat-1604', request(route) {
    if (route === 'free-text/interpret') return new Promise(resolve => { resolveAction = resolve; });
  }});
  f.submit('塞在坐垫下面', true);
  assert.ok(await waitFor(() => resolveAction));
  assert.equal(currentSkip(f)(), true);
  resolveAction({ok: true, action: 'choose', choice: 'A'});
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.equal(f.session(), null);
  assert.deepEqual(f.clips, []);
  assert.deepEqual(f.prompts.map(p => p.seatStage), ['question', 'waiting']);
  assert.deepEqual(f.calls.map(c => c.route), ['route/start', 'free-text/interpret', 'route/end']);
  assert.ok(!JSON.stringify(f.page.NekoNewUserIcebreakerState.readStore()).includes('塞在坐垫下面'));
});
