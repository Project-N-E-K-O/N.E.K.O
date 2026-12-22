const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');

const { chatHostContext, runMigratedPartInContext } = require('../../static/app-part-test-utils.cjs');

function createRuntime(initialCatMindState, options = {}) {
  const listeners = new Map();
  const timers = [];
  const publishedReasons = [];
  const observations = [];
  let timerSeq = 0;
  const catMindState = Object.assign({
    active: true,
    tier: 'cat1',
    enteredAt: 1000,
  }, initialCatMindState || {});
  let compactChatState = 'default';
  const hostParts = {
    getCurrentChatSurfaceMode: () => 'compact',
    setCompactChatState(next) {
      compactChatState = next;
    },
    normalizeMessage(message) {
      return message;
    },
    _sortKeySeq: 0,
    renderWindow() {},
  };
  const window = {
    location: { pathname: '/' },
    nekoCatMind: {
      getState: () => ({ ...catMindState }),
      observe(payload) {
        observations.push(payload);
        return payload;
      },
    },
    postGoodbyeChatComposerHiddenState: (_hidden, reason) => {
      publishedReasons.push(reason);
    },
    addEventListener(name, listener) {
      const bucket = listeners.get(name) || [];
      bucket.push(listener);
      listeners.set(name, bucket);
    },
    dispatchEvent(event) {
      (listeners.get(event.type) || []).forEach(listener => listener(event));
    },
    setTimeout(callback) {
      timerSeq += 1;
      timers.push({ id: timerSeq, callback, cancelled: false });
      return timerSeq;
    },
    clearTimeout(id) {
      const timer = timers.find(candidate => candidate.id === id);
      if (timer) timer.cancelled = true;
    },
  };
  const runtimeMath = Object.create(Math);
  runtimeMath.random = typeof options.random === 'function' ? options.random : Math.random;
  const stretchRequests = [];
  if (Object.prototype.hasOwnProperty.call(options, 'stretchStarted')) {
    window.NekoCatIdlePresentation = {
      requestCat1HissStretch() {
        stretchRequests.push({ tier: catMindState.tier, enteredAt: catMindState.enteredAt });
        return options.stretchStarted === true;
      },
    };
  }
  class CustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  }
  const context = vm.createContext({
    window,
    CustomEvent,
    console,
    Date,
    Math: runtimeMath,
    Number,
    Object,
    Array,
  });
  chatHostContext(context, hostParts);
  runMigratedPartInContext('frontend/app-shell/src/chat-host/cat-local-chat-lexicon.ts', context).initCatLocalChatLexicon();
  runMigratedPartInContext('frontend/app-shell/src/chat-host/cat-local-chat.ts', context).initCatLocalChat();

  return {
    window,
    hostParts,
    catMindState,
    observations,
    stretchRequests,
    publishedReasons,
    runNextTimer() {
      const timer = timers.shift();
      if (timer && !timer.cancelled) timer.callback();
    },
    pendingTimerCount() {
      return timers.filter(timer => !timer.cancelled).length;
    },
    get compactChatState() {
      return compactChatState;
    },
  };
}

test('cat replies are composed from separate vocabulary atom groups', () => {
  const runtime = createRuntime();
  const lexicon = runtime.window.nekoCatLocalChatLexicon;
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.deepEqual(Array.from(lexicon.meows), ['喵']);
  assert.deepEqual(Array.from(lexicon.tiers.cat1.meows), [
    '喵', '喵', '喵', '喵', '喵', '喵', '喵', '喵呜',
  ]);
  assert.equal(lexicon.tiers.cat2.meows, undefined);
  assert.equal(lexicon.tiers.cat3.meows, undefined);
  assert.deepEqual(Array.from(lexicon.tiers.cat2.meowCounts), [1, 1, 2]);
  assert.deepEqual(Array.from(lexicon.tiers.cat3.meowCounts), [1]);
  assert.deepEqual(Array.from(lexicon.punctuation.drowsy), ['。', '～', '……']);
  assert.deepEqual(Array.from(lexicon.punctuation.sleeping), ['。', '……', '……。']);
  Object.values(lexicon.punctuation).flat().forEach(token => assert.equal(token.includes('喵'), false));
  Object.values(lexicon.kaomoji).flat().forEach(token => assert.equal(token.includes('喵'), false));
  assert.equal(lexicon.punctuation.gentle, undefined);
  assert.equal(lexicon.punctuation.sleepy, undefined);
  assert.equal(lexicon.kaomoji.gentle, undefined);
  assert.equal(lexicon.kaomoji.sleepy, undefined);
  assert.equal(lexicon.tiers.cat2.kaomojiGroup, 'drowsy');
  assert.equal(lexicon.tiers.cat3.kaomojiGroup, 'sleeping');
  ['(＾▽＾)', '(・_・?)', '(⊙_⊙)', '(¬‿¬)', '(〃ω〃)', '(¬_¬)']
    .forEach(face => assert.ok(lexicon.kaomoji.lively.includes(face)));
  assert.ok(lexicon.kaomoji.drowsy.includes('(´ぅω・｀)'));
  assert.ok(lexicon.kaomoji.sleeping.includes('(-_-)zzz'));
  assert.deepEqual(Array.from(lexicon.easterEggs.hissStretch.voices), ['哈', '嘶....哈']);
  assert.deepEqual(Array.from(lexicon.easterEggs.hissStretch.punctuation), ['～', '！！！']);
  assert.deepEqual(Array.from(lexicon.easterEggs.hissStretch.kaomoji), [
    'ฅ(`ꈊ´ฅ)',
    '(ฅ`ω´ฅ)',
  ]);

  const cat1Reply = manager.composeReply('cat1', () => 0);
  const cat3Reply = manager.composeReply('cat3', () => 0.999);
  const hissReply = manager.composeHissStretchReply(() => 0.999);
  assert.match(cat1Reply, /喵/);
  assert.match(cat3Reply, /喵/);
  assert.equal(hissReply, '嘶....哈！！！(ฅ`ω´ฅ)');
  assert.equal(cat1Reply.includes('听见'), false);
  assert.equal(cat3Reply.includes('知道'), false);
});

test('cat replies mix voice atoms with optional internal punctuation', () => {
  const runtime = createRuntime();
  const manager = runtime.window.nekoCatLocalChatManager;
  const values = [
    0.999, // four voice atoms
    0, 0.999, 0, // first 喵 + infix ～
    0, 0,        // second 喵 + no infix
    0, 0,        // third 喵 + no infix
    0,           // fourth 喵
    0.7,         // terminal ！！！
    0,           // no leading pause
    0,           // no kaomoji
  ];
  let index = 0;
  const reply = manager.composeReply('cat1', () => values[index++] ?? 0);

  assert.equal(reply, '喵～喵喵喵！！！');
});

test('CAT1 hiss easter egg starts stretch before showing its text and sticker', () => {
  const runtime = createRuntime({}, { random: () => 0, stretchStarted: true });
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.equal(manager.submit({ requestId: 'hiss', text: '摸一下', enteredAt: 1000 }), true);
  assert.equal(manager.submit({ requestId: 'hiss', text: '重复摸一下', enteredAt: 1000 }), true);
  runtime.runNextTimer();

  const items = manager.getSnapshot().items;
  assert.equal(runtime.stretchRequests.length, 1);
  assert.deepEqual(Array.from(items, item => item.role), ['user', 'assistant', 'assistant']);
  assert.equal(items.at(-2).text, '哈～ฅ(`ꈊ´ฅ)');
  assert.equal(items.at(-1).text, '');
  assert.equal(items.at(-1).imageUrl, '/static/assets/neko-idle/thought-items/cat1-chat-angry.gif');
  assert.equal(items.at(-1).imageAlt, '哈～ฅ(`ꈊ´ฅ)');
  assert.equal(items.at(-1).imageWidth, 512);
  assert.equal(items.at(-1).imageHeight, 512);
  const displayMessages = runtime.hostParts.getCatLocalChatDisplayMessages();
  assert.deepEqual(Array.from(displayMessages.at(-1).blocks, block => block.type), ['image']);
  assert.equal(runtime.observations.filter(item => item.type === 'cat_local_text_received').length, 1);
});

test('CAT1 hiss easter egg uses an exact five-percent boundary', () => {
  const randomValues = [0, 0.05];
  const runtime = createRuntime({}, {
    random: () => randomValues.shift() ?? 0,
    stretchStarted: true,
  });
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.equal(manager.submit({ requestId: 'outside-hiss-rate', text: '刚好边界', enteredAt: 1000 }), true);
  runtime.runNextTimer();

  assert.equal(runtime.stretchRequests.length, 0);
  assert.match(manager.getSnapshot().items.at(-1).text, /喵/);
});

test('hiss easter egg falls back to meow when stretch cannot start', () => {
  const runtime = createRuntime({}, { random: () => 0, stretchStarted: false });
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.equal(manager.submit({ requestId: 'blocked-hiss', text: '贴边也回应', enteredAt: 1000 }), true);
  runtime.runNextTimer();

  const reply = manager.getSnapshot().items.at(-1).text;
  assert.equal(runtime.stretchRequests.length, 1);
  assert.match(reply, /喵/);
  assert.equal(reply.includes('ฅ(`ꈊ´ฅ)'), false);
  assert.equal(reply.includes('(ฅ`ω´ฅ)'), false);
});

test('hiss easter egg is not requested outside CAT1', () => {
  const runtime = createRuntime({ tier: 'cat2' }, { random: () => 0, stretchStarted: true });
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.equal(manager.submit({ requestId: 'cat2-no-hiss', text: '继续打盹', enteredAt: 1000 }), true);
  runtime.runNextTimer();

  assert.equal(runtime.stretchRequests.length, 0);
  assert.match(manager.getSnapshot().items.at(-1).text, /喵/);
});

test('canonical cat chat deduplicates requests and replies in submission order', () => {
  const runtime = createRuntime();
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.equal(manager.submit({ requestId: 'r1', text: '第一条', enteredAt: 1000 }), true);
  assert.equal(manager.submit({ requestId: 'r1', text: '重复', enteredAt: 1000 }), true);
  assert.equal(manager.submit({ requestId: 'r2', text: '第二条', enteredAt: 1000 }), true);
  assert.equal(manager.getSnapshot().items.length, 2);
  assert.deepEqual(Array.from(runtime.observations, item => item.type), [
    'cat_local_text_received',
    'cat_local_text_received',
  ]);
  assert.deepEqual(Array.from(runtime.observations, item => item.detail.requestId), ['r1', 'r2']);
  assert.equal(runtime.observations.some(item => JSON.stringify(item).includes('第一条')), false);
  assert.equal(runtime.observations.some(item => JSON.stringify(item).includes('第二条')), false);

  while (runtime.pendingTimerCount()) runtime.runNextTimer();

  const items = manager.getSnapshot().items;
  assert.deepEqual(Array.from(items, item => item.role), ['user', 'user', 'assistant', 'assistant']);
  assert.deepEqual(Array.from(items.filter(item => item.role === 'user'), item => item.text), ['第一条', '第二条']);
  assert.equal(items.filter(item => item.requestId === 'r1' && item.role === 'assistant').length, 1);
  assert.equal(items.filter(item => item.requestId === 'r2' && item.role === 'assistant').length, 1);
  assert.equal(items.filter(item => item.role === 'assistant').every(item => item.text.includes('喵')), true);
  assert.equal(runtime.publishedReasons.includes('cat-local-chat-user'), true);
  assert.equal(runtime.publishedReasons.includes('cat-local-chat-reply'), true);
});

test('Cat Mind observation failure does not break the accepted local reply', () => {
  const runtime = createRuntime();
  const manager = runtime.window.nekoCatLocalChatManager;
  runtime.window.nekoCatMind.observe = () => { throw new Error('Cat Mind unavailable'); };

  assert.equal(manager.submit({ requestId: 'observe-failure', text: '仍然回复', enteredAt: 1000 }), true);
  while (runtime.pendingTimerCount()) runtime.runNextTimer();

  const items = manager.getSnapshot().items;
  assert.deepEqual(Array.from(items, item => item.role), ['user', 'assistant']);
  assert.match(items[1].text, /喵/);
});

test('missing lexicon invalidates a pending reply instead of appending an empty bubble', () => {
  const runtime = createRuntime();
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.equal(manager.submit({ requestId: 'missing-lexicon', text: '还能看到吗', enteredAt: 1000 }), true);
  delete runtime.window.nekoCatLocalChatLexicon;
  runtime.runNextTimer();

  const items = manager.getSnapshot().items;
  assert.deepEqual(Array.from(items, item => item.role), ['user']);
  assert.equal(items.some(item => item.text === ''), false);
  assert.equal(runtime.pendingTimerCount(), 0);
  assert.equal(runtime.publishedReasons.includes('cat-local-chat-reply-invalidated'), true);
});

test('cycle exit invalidates pending replies and standalone pages cannot become authoritative', () => {
  const runtime = createRuntime();
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.equal(manager.submit({ requestId: 'r3', text: '等回复', enteredAt: 1000 }), true);
  runtime.catMindState.active = false;
  runtime.catMindState.tier = 'none';
  runtime.catMindState.enteredAt = 0;
  runtime.runNextTimer();
  assert.deepEqual(Array.from(manager.getSnapshot().items), []);
  assert.equal(manager.getSnapshot().active, false);

  runtime.window.location.pathname = '/chat';
  runtime.catMindState.active = true;
  runtime.catMindState.tier = 'cat1';
  runtime.catMindState.enteredAt = 2000;
  assert.equal(manager.submit({ requestId: 'standalone', text: '不能本地处理', enteredAt: 2000 }), false);
});

test('an older cross-window snapshot cannot revive an ended cat cycle', () => {
  const runtime = createRuntime();
  const manager = runtime.window.nekoCatLocalChatManager;

  assert.equal(manager.applySnapshot({
    active: false,
    tier: 'none',
    enteredAt: 0,
    items: [],
    updatedAt: 3000,
  }), true);
  assert.equal(runtime.compactChatState, 'default');
  assert.equal(manager.applySnapshot({
    active: true,
    tier: 'cat1',
    enteredAt: 1000,
    items: [{ id: 'old', role: 'assistant', text: '喵', sequence: 1 }],
    updatedAt: 2000,
  }), false);
  assert.equal(manager.getSnapshot().active, false);
  assert.deepEqual(Array.from(manager.getSnapshot().items), []);
});

test('the real cat appearance event opens compact input and closes the same cycle', () => {
  const runtime = createRuntime({ active: false, tier: 'none', enteredAt: 0 });
  const manager = runtime.window.nekoCatLocalChatManager;
  assert.equal(manager.getSnapshot().active, false);

  runtime.catMindState.active = true;
  runtime.catMindState.tier = 'cat1';
  runtime.catMindState.enteredAt = 4000;
  runtime.window.dispatchEvent({ type: 'neko:cat-local-active-change' });

  assert.equal(manager.getSnapshot().active, true);
  assert.equal(manager.getSnapshot().enteredAt, 4000);
  assert.equal(runtime.compactChatState, 'input');
  assert.equal(runtime.publishedReasons.includes('cat-local-active-change'), true);

  runtime.catMindState.active = false;
  runtime.catMindState.tier = 'none';
  runtime.catMindState.enteredAt = 0;
  runtime.window.dispatchEvent({ type: 'neko:cat-local-active-change' });
  assert.equal(manager.getSnapshot().active, false);
  assert.deepEqual(Array.from(manager.getSnapshot().items), []);
  assert.equal(runtime.compactChatState, 'default');
});

test('the existing goodbye clear event also closes temporary cat chat', () => {
  const runtime = createRuntime();
  const manager = runtime.window.nekoCatLocalChatManager;
  assert.equal(manager.submit({ requestId: 'before-switch', text: '切角色前', enteredAt: 1000 }), true);

  runtime.catMindState.active = false;
  runtime.catMindState.tier = 'none';
  runtime.catMindState.enteredAt = 0;
  runtime.window.dispatchEvent({ type: 'neko:goodbye-state-cleared' });

  assert.equal(manager.getSnapshot().active, false);
  assert.deepEqual(Array.from(manager.getSnapshot().items), []);
  assert.equal(runtime.pendingTimerCount(), 0);
  assert.equal(runtime.publishedReasons.includes('goodbye-state-cleared'), true);
});

// --- Cat Mind feedback integration ---

function createFeedbackRuntime(options = {}) {
  const listeners = new Map();
  const timers = [];
  const intervals = [];
  const requests = [];
  const completedActions = [];
  let timerSequence = 0;
  let now = 1000;
  let autoCompleted = false;

  class EventTargetLike {
    addEventListener(type, listener) {
      const bucket = listeners.get(type) || [];
      bucket.push(listener);
      listeners.set(type, bucket);
    }

    dispatchEvent(event) {
      (listeners.get(event.type) || []).slice().forEach(listener => listener.call(window, event));
      return true;
    }
  }

  class CustomEventLike {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail || {};
    }
  }

  const window = new EventTargetLike();
  window.location = { pathname: '/' };
  const hostParts = {
    getCurrentChatSurfaceMode: () => 'compact',
    setCompactChatState() {},
    _sortKeySeq: 0,
    renderWindow() {},
  };
  window.postGoodbyeChatComposerHiddenState = () => {};
  window.setTimeout = (callback, delay = 0) => {
    timerSequence += 1;
    timers.push({ id: timerSequence, callback, delay: Number(delay) || 0, cancelled: false });
    return timerSequence;
  };
  window.clearTimeout = id => {
    const timer = timers.find(candidate => candidate.id === id);
    if (timer) timer.cancelled = true;
  };
  window.setInterval = (callback, delay = 0) => {
    intervals.push({ callback, delay });
    return intervals.length;
  };
  window.clearInterval = () => {};

  const runtimeGates = Object.assign({
    returnPending: false,
    dragPending: false,
    dragging: false,
    transitionActive: false,
    activeIndependentAction: false,
    returnBallVisible: true,
    validCatRuntime: true,
    chatSurfaceDragging: false,
    yarnDragActive: false,
    yarnSettling: false,
    edgePeekActive: false,
  }, options.gates || {});

  window.NekoCatMindActionProviders = {
    getRuntimeGateSnapshot: () => ({ ...runtimeGates }),
    dryRun: () => ({ allowed: true, reason: 'allowed' }),
  };

  const context = vm.createContext({
    window,
    CustomEvent: CustomEventLike,
    console,
    Date: { now: () => now },
    Math,
    Number,
    Object,
    Array,
    Map,
    Set,
  });

  vm.runInContext(flatDomainScript('static/app/app-cat-mind.js'), context, { filename: 'app-cat-mind.js' });

  window.addEventListener('neko:cat-mind:action-request', event => {
    const request = event.detail;
    requests.push(request);
    if (options.autoCompleteFirstAction !== true || autoCompleted) return;
    autoCompleted = true;
    const runId = 'local-text-run-1';
    assert.equal(window.nekoCatMind.acknowledgeActionRequest({
      requestId: request.requestId,
      actionId: request.actionId,
      status: 'accepted',
      runId,
      timestamp: now,
    }), true);
    assert.equal(window.nekoCatMind.acknowledgeActionRequest({
      requestId: request.requestId,
      actionId: request.actionId,
      status: 'started',
      runId,
      timestamp: now,
    }), true);
    now += 1;
    window.dispatchEvent(new CustomEventLike('neko:cat-mind:action-result', {
      detail: {
        actionId: request.actionId,
        result: 'done',
        reason: 'local-text-feedback-test',
        source: 'cat_mind',
        tier: 'cat1',
        timestamp: now,
        detail: { requestId: request.requestId, runId },
      },
    }));
    completedActions.push(request.actionId);
  });

  window.dispatchEvent(new CustomEventLike('neko:cat-local-active-change', {
    detail: { active: true, source: 'manual-goodbye', timestamp: now },
  }));
  chatHostContext(context, hostParts);
  runMigratedPartInContext('frontend/app-shell/src/chat-host/cat-local-chat-lexicon.ts', context).initCatLocalChatLexicon();
  runMigratedPartInContext('frontend/app-shell/src/chat-host/cat-local-chat.ts', context).initCatLocalChat();

  function runZeroDelayTimers() {
    let remaining = 100;
    while (remaining > 0) {
      const index = timers.findIndex(timer => !timer.cancelled && timer.delay === 0);
      if (index < 0) return;
      const [timer] = timers.splice(index, 1);
      timer.callback();
      remaining -= 1;
    }
    throw new Error('zero-delay scheduler did not settle');
  }

  return {
    window,
    manager: window.nekoCatLocalChatManager,
    requests,
    completedActions,
    runtimeGates,
    runZeroDelayTimers,
    finishReturn() {
      window.dispatchEvent(new CustomEventLike('neko:cat-local-active-change', {
        detail: {
          active: false,
          returnCommitted: true,
          returnSource: 'live2d-return-click',
          timestamp: now,
        },
      }));
    },
    setNow(value) { now = value; },
    get now() { return now; },
  };
}

function mergeDose(current, dose) {
  return current + 100 * dose * (1 - current / 100) * (1 + 0.8 * current / 100);
}

test('accepted local text adds one bounded feedback per request without retaining text', () => {
  const runtime = createFeedbackRuntime();
  runtime.runZeroDelayTimers();
  runtime.setNow(2000);

  assert.equal(runtime.manager.submit({ requestId: 'same-ms-a', text: '第一条正文', enteredAt: 1000 }), true);
  assert.equal(runtime.manager.submit({ requestId: 'same-ms-a', text: '重复正文', enteredAt: 1000 }), true);
  assert.equal(runtime.manager.submit({ requestId: 'same-ms-b', text: '第二条正文', enteredAt: 1000 }), true);

  const state = runtime.window.nekoCatMind.getState();
  const expected = mergeDose(mergeDose(22, 0.109828), 0.109828);
  assert.ok(Math.abs(state.fields.interaction_need - expected) < 1e-12);
  assert.equal(state.fields.satiety, 78);
  assert.equal(state.fields.energy, 79.33333);

  const events = runtime.window.nekoCatMind.getRecentEvents()
    .filter(event => event.type === 'cat_local_text_received');
  assert.equal(events.length, 2);
  assert.deepEqual(Array.from(events, event => event.category), ['user', 'user']);
  assert.deepEqual(Array.from(events, event => event.detail.requestId), ['same-ms-a', 'same-ms-b']);
  assert.equal(JSON.stringify(events).includes('第一条正文'), false);
  assert.equal(JSON.stringify(events).includes('第二条正文'), false);
});

test('Cat Mind deduplicates one local request across timestamps and sources', () => {
  const runtime = createFeedbackRuntime();
  runtime.runZeroDelayTimers();

  const observe = (requestId, timestamp, source) => runtime.window.nekoCatMind.observe({
    type: 'cat_local_text_received',
    source,
    tier: 'cat1',
    timestamp,
    detail: { requestId, enteredAt: 1000 },
  });

  assert.ok(observe('stable-request', 2000, 'cat-local-chat'));
  assert.equal(observe('stable-request', 3000, 'duplicated-window'), null);
  assert.ok(observe('different-request', 3000, 'duplicated-window'));

  const state = runtime.window.nekoCatMind.getState();
  assert.ok(Math.abs(state.fields.interaction_need - mergeDose(mergeDose(22, 0.109828), 0.109828)) < 1e-12);
  const events = runtime.window.nekoCatMind.getRecentEvents()
    .filter(event => event.type === 'cat_local_text_received');
  assert.deepEqual(Array.from(events, event => event.detail.requestId), [
    'stable-request',
    'different-request',
  ]);
});

test('one to three local interactions can create an ordinary CAT1 action opportunity', () => {
  const runtime = createFeedbackRuntime();
  runtime.runZeroDelayTimers();
  assert.equal(runtime.requests.length, 0);

  for (let count = 1; count <= 3 && runtime.requests.length === 0; count += 1) {
    runtime.setNow(1000 + count);
    assert.equal(runtime.manager.submit({
      requestId: 'opportunity-' + count,
      text: '互动 ' + count,
      enteredAt: 1000,
    }), true);
    runtime.runZeroDelayTimers();
  }

  assert.equal(runtime.requests.length, 1);
  assert.ok([
    'cat1_social_ping',
    'cat1_small_move',
    'cat1_play_yarn',
    'cat1_eat_snack',
  ].includes(runtime.requests[0].actionId));
  const candidates = runtime.window.nekoCatMind.getDebugSnapshot().lastDecision.candidates;
  const byId = Object.fromEntries(Array.from(candidates, candidate => [candidate.actionId, candidate]));
  assert.ok(byId.cat1_social_ping.eligibilityScore > byId.cat1_eat_snack.eligibilityScore);
  assert.ok(byId.cat1_small_move.eligibilityScore > byId.cat1_eat_snack.eligibilityScore);
  assert.ok(byId.cat1_play_yarn.eligibilityScore > byId.cat1_eat_snack.eligibilityScore);
});

test('local feedback cannot bypass an existing hard gate', () => {
  const runtime = createFeedbackRuntime({ gates: { edgePeekActive: true } });
  runtime.runZeroDelayTimers();

  for (let count = 1; count <= 3; count += 1) {
    runtime.setNow(1000 + count);
    assert.equal(runtime.manager.submit({
      requestId: 'edge-' + count,
      text: '贴边时仍能喵 ' + count,
      enteredAt: 1000,
    }), true);
    runtime.runZeroDelayTimers();
  }

  assert.equal(runtime.requests.length, 0);
  assert.equal(runtime.manager.getSnapshot().items.filter(item => item.role === 'user').length, 3);
  assert.ok(runtime.window.nekoCatMind.getState().fields.interaction_need > 22);
  assert.equal(runtime.window.nekoCatMind.getDebugSnapshot().lastDecision.reason, 'edge_peek_active');
});

test('a strict action completed after local text remains in the return summary', () => {
  const runtime = createFeedbackRuntime({ autoCompleteFirstAction: true });
  runtime.runZeroDelayTimers();

  for (let count = 1; count <= 3 && runtime.completedActions.length === 0; count += 1) {
    runtime.setNow(1000 + count);
    runtime.manager.submit({
      requestId: 'summary-' + count,
      text: '促成动作 ' + count,
      enteredAt: 1000,
    });
    runtime.runZeroDelayTimers();
  }
  assert.equal(runtime.completedActions.length, 1);

  runtime.finishReturn();
  const summary = runtime.window.nekoCatMind.getReturnSummaryDraft();
  assert.ok(summary);
  const expectedHighlight = {
    cat1_social_ping: 'social_ping',
    cat1_eat_snack: 'ate_snack',
    cat1_small_move: 'small_move',
    cat1_play_yarn: 'played_yarn',
  }[runtime.completedActions[0]];
  assert.deepEqual(JSON.parse(JSON.stringify(summary.episode)), {
    kind: 'activity',
    highlight: expectedHighlight,
  });
});
