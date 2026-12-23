const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const catMindSource = flatDomainScript('static/app/app-cat-mind.js');

class EventTargetLike {
  constructor() {
    this.listeners = new Map();
  }

  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }

  dispatchEvent(event) {
    for (const handler of (this.listeners.get(event.type) || []).slice()) {
      handler.call(this, event);
    }
    return true;
  }
}

class CustomEventLike {
  constructor(type, init = {}) {
    this.type = type;
    this.detail = init.detail || {};
  }
}

function createProbe() {
  let now = 1000;
  const timers = [];
  const requests = [];
  const win = new EventTargetLike();
  win.setTimeout = (callback) => {
    timers.push(callback);
    return timers.length;
  };
  let tick, restChanged;
  let resting = true;
  win.setInterval = callback => { tick = callback; return 1; };
  win.clearInterval = () => {};
  const context = {
    window: win,
    CustomEvent: CustomEventLike,
    Date: { now: () => now },
    console,
  };
  vm.createContext(context);
  vm.runInContext(catMindSource, context);
  win.NekoCatMindActionProviders = {
    isResting: () => resting,
    watchRest(listener) { restChanged = listener; return () => { restChanged = null; }; },
    getRuntimeGateSnapshot() {
      return {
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
      };
    },
    dryRun() {
      return { allowed: false, reason: 'probe_provider_disabled' };
    },
  };
  win.addEventListener('neko:cat-mind:action-request', (event) => requests.push(event.detail));

  const flush = () => {
    let remaining = 200;
    while (timers.length && remaining-- > 0) timers.shift()();
    assert.ok(remaining > 0, 'probe scheduler must stay asynchronous and bounded');
  };
  const observe = (type, detail = {}, timestamp = ++now) => {
    win.dispatchEvent(new CustomEventLike('neko:cat-mind:observation', {
      detail: { type, source: 'interaction-consequence-test', tier: 'cat1', timestamp, detail },
    }));
    flush();
    return timestamp;
  };
  const dispatchReturnBallMove = (detail = {}) => {
    now += 1;
    win.dispatchEvent(new CustomEventLike('neko:return-ball-manual-move', {
      detail: { ...detail, timestamp: Number(detail.timestamp) || now },
    }));
    flush();
  };
  const snapshot = () => ({
    fields: { ...win.nekoCatMind.getState().fields },
    scores: Object.fromEntries(
      win.nekoCatMind.getDebugSnapshot().actionScores
        .filter((item) => item.actionId.startsWith('cat1_'))
        .map((item) => [item.actionId, item.score])
    ),
    intents: JSON.parse(JSON.stringify(
      win.nekoCatMind.getDebugSnapshot().actionIntentEvidence
    )),
  });

  const setCatActive = (active) => {
    win.dispatchEvent(new CustomEventLike('neko:cat-local-active-change', {
      detail: { active, source: 'manual-goodbye', timestamp: now },
    }));
    flush();
  };
  setCatActive(true);
  const getState = () => win.nekoCatMind.getState();
  const recentEvents = () => JSON.parse(JSON.stringify(win.nekoCatMind.getRecentEvents()));
  const advanceTime = (milliseconds) => { now += milliseconds; };
  return {
    observe, dispatchReturnBallMove, snapshot, recentEvents, requests, advanceTime, getState, setCatActive,
    mind: win.nekoCatMind,
    tick() { tick(); flush(); },
    rest(value) { resting = value; restChanged(); },
    tier(tier) { win.nekoCatMind.observe({ type: 'tier_changed', tier, timestamp: now }); flush(); },
  };
}

function runScenario(events) {
  const runtime = createProbe();
  const before = runtime.snapshot();
  for (const event of events) runtime.observe(event.type, event.detail || {});
  return { runtime, before, after: runtime.snapshot() };
}

function scoreDelta(result, actionId) {
  return result.after.scores[actionId] - result.before.scores[actionId];
}

function assertClose(actual, expected) {
  assert.ok(Math.abs(actual - expected) < 1e-9, `${actual} !== ${expected}`);
}

function mergeInteractionDose(current, dose) {
  return current + 100 * dose * (1 - current / 100) * (1 + 0.8 * current / 100);
}

test('recent cat interactions use accepted user events and keep only the latest three times', () => {
  const runtime = createProbe();
  const times = () => Array.from(runtime.getState().recentCatInteractionTimes);
  runtime.observe('global_user_activity');
  runtime.observe('desktop_occlusion_or_layer_change');
  runtime.observe('cat1_walk_done_near_chat');
  runtime.observe('chat_yarn_drag_completed', { userInitiated: true, endedNearCat: false, pathDistancePx: 100 });
  assert.deepEqual(times(), []);

  const firstHover = runtime.observe('cat_hover_reaction');
  runtime.observe('cat_hover_reaction');
  assert.deepEqual(times(), [firstHover]);
  runtime.advanceTime(1500);
  const secondHover = runtime.observe('cat_hover_reaction');
  assert.deepEqual(times(), [firstHover, secondHover]);

  const text = runtime.observe('cat_local_text_received', { requestId: 'text-1' });
  runtime.observe('cat_local_text_received', { requestId: 'text-1' });
  assert.deepEqual(times(), [firstHover, secondHover, text]);
  runtime.observe('cat_local_text_received', { requestId: 'text-2' }, text);
  assert.deepEqual(times(), [secondHover, text, text]);
  const pop = runtime.observe('thought_bubble_pop');
  runtime.observe('thought_bubble_pop', { reason: 'delayed-old-event' }, firstHover);
  runtime.observe('thought_bubble_pop', { reason: 'previous-cat-session' }, 999);
  assert.deepEqual(times(), [text, text, pop]);

  runtime.getState().recentCatInteractionTimes.length = 0;
  assert.deepEqual(times(), [text, text, pop]);
  runtime.setCatActive(false);
  runtime.setCatActive(true);
  assert.deepEqual(times(), []);
});

test('hover, ordinary drag, and rapid drag produce distinct scored consequences', () => {
  const hover = runScenario([{ type: 'cat_hover_reaction' }]);
  const ordinary = runScenario([
    { type: 'drag_start' },
    { type: 'drag_end', detail: { activityId: 'ordinary-drag', pathDistancePx: 160, durationMs: 2200 } },
  ]);
  const rapid = runScenario([
    { type: 'drag_start' },
    { type: 'rapid_drag' },
    { type: 'drag_end', detail: { activityId: 'rapid-drag', pathDistancePx: 160, durationMs: 2200 } },
  ]);

  assert.deepEqual(hover.before.fields, { satiety: 78, energy: 79.33333, interaction_need: 22 });
  assertClose(hover.after.fields.interaction_need, 22.926269344);
  assertClose(hover.after.fields.energy, 79.33333 - 0.1);
  assert.equal(hover.after.fields.satiety, 78);
  assertClose(ordinary.after.fields.satiety, 74);
  assertClose(ordinary.after.fields.energy, 74.61193);
  const dropDose = 0.194242;
  assertClose(ordinary.after.fields.interaction_need, mergeInteractionDose(mergeInteractionDose(22, 0.01), dropDose));
  for (const action of ['cat1_social_ping', 'cat1_small_move', 'cat1_play_yarn']) {
    assert.ok(scoreDelta(hover, action) > 0);
    assert.ok(scoreDelta(ordinary, action) > scoreDelta(hover, action));
  }

  assertClose(rapid.after.fields.satiety, ordinary.after.fields.satiety);
  assertClose(rapid.after.fields.energy, 74.61193);
  assertClose(rapid.after.fields.interaction_need,
    mergeInteractionDose(mergeInteractionDose(mergeInteractionDose(22, 0.01), 0.08), 0.437265));
  assert.ok(rapid.after.fields.interaction_need > ordinary.after.fields.interaction_need);
  assert.ok(scoreDelta(rapid, 'cat1_play_yarn') > scoreDelta(ordinary, 'cat1_play_yarn'));
  assert.ok(scoreDelta(rapid, 'cat1_small_move') > scoreDelta(ordinary, 'cat1_small_move'));

  for (const result of [hover, ordinary, rapid]) {
    assert.deepEqual(result.after.intents, {}, 'generic interaction intensity must stay in the three needs');
    assert.equal(result.runtime.requests.length, 0, 'disabled providers must prevent an action request');
  }
});

test('a strong yarn offer changes only play intent while bubble pop satisfies contact', () => {
  const yarn = runScenario([{
    type: 'chat_yarn_drag_completed',
    detail: {
      userInitiated: true,
      startedFarFromCat: true,
      endedNearCat: true,
      startDistanceToCatPx: 320,
      endDistanceToCatPx: 20,
      directApproachDistancePx: 300,
      pathDistancePx: 310,
      movementThresholdPx: 24,
    },
  }]);
  for (const field of Object.keys(yarn.before.fields)) {
    assert.equal(yarn.after.fields[field], yarn.before.fields[field]);
  }
  assert.ok(scoreDelta(yarn, 'cat1_play_yarn') > 81);
  for (const actionId of ['cat1_social_ping', 'cat1_eat_snack', 'cat1_small_move']) {
    assert.equal(scoreDelta(yarn, actionId), 0);
  }
  assert.equal(yarn.after.intents.cat1_play_yarn.reason, 'yarn_offer_far_to_near');
  assert.equal(yarn.runtime.requests.length, 0, 'intent must not bypass a rejected provider');
  assert.equal(yarn.runtime.getState().recentCatInteractionTimes.length, 1);

  const hoverOnly = runScenario([{ type: 'cat_hover_reaction' }]);
  const popped = runScenario([
    { type: 'cat_hover_reaction' },
    { type: 'thought_bubble_pop' },
  ]);
  assert.equal(popped.after.fields.satiety, hoverOnly.after.fields.satiety);
  assertClose(popped.after.fields.energy, hoverOnly.after.fields.energy);
  assertClose(popped.after.fields.interaction_need, hoverOnly.after.fields.interaction_need * 0.72);
  assert.ok(popped.after.scores.cat1_social_ping < hoverOnly.after.scores.cat1_social_ping);
  assert.ok(popped.after.scores.cat1_play_yarn < hoverOnly.after.scores.cat1_play_yarn);
});

test('repeated real movement accumulates hunger and fatigue without creating action intent', () => {
  const repeated = runScenario(Array.from({ length: 6 }, (_, index) => ([
    { type: 'drag_start' },
    {
      type: 'drag_end',
      detail: {
        activityId: `repeated-move-${index}`,
        pathDistancePx: 160,
        durationMs: 2200,
      },
    },
  ])).flat());
  assertClose(repeated.after.fields.satiety, 54);
  assertClose(repeated.after.fields.energy, 51.00493);
  for (let i = 6; i < 60; i++) {
    const detail = { activityId: `full-${i}`, pathDistancePx: 160, durationMs: 2200 };
    repeated.runtime.observe('drag_start', detail);
    repeated.runtime.observe('drag_end', detail);
  }
  const after = repeated.runtime.snapshot();
  assert.ok(after.fields.energy < 20);
  assert.ok(after.scores.cat1_eat_snack > repeated.before.scores.cat1_eat_snack);
  assert.deepEqual(after.intents, {});
});

test('duplicate drag terminals settle interaction and physical feedback only once', () => {
  const runtime = createProbe();
  const times = () => Array.from(runtime.getState().recentCatInteractionTimes);
  runtime.observe('drag_start');
  runtime.observe('drag_cancelled', { activityId: 'unmoved-press', pathDistancePx: 0 });
  runtime.observe('drag_start');
  runtime.observe('rapid_drag');
  assert.deepEqual(times(), []);
  const end = runtime.observe('drag_end', {
    activityId: 'deduplicated-terminal',
    pathDistancePx: 160,
    durationMs: 2200,
  });
  const settled = runtime.snapshot();

  runtime.observe('drag_end', {
    activityId: 'deduplicated-terminal',
    pathDistancePx: 160,
    durationMs: 2200,
  });
  assert.deepEqual(runtime.snapshot().fields, settled.fields);
  assert.deepEqual(times(), [end]);

  const cancelled = runtime.observe('drag_cancelled', {
    activityId: 'moved-before-cancel',
    pathDistancePx: 100,
    durationMs: 800,
  });
  assert.deepEqual(times(), [end, cancelled]);
});

test('delayed end-only terminal does not reuse rapid feedback from a stale gesture', () => {
  const runtime = createProbe();
  runtime.observe('drag_start');
  runtime.observe('rapid_drag');
  const beforeTerminal = runtime.snapshot().fields;

  runtime.advanceTime(10 * 1000);
  runtime.observe('drag_end', { activityId: 'delayed-end-only-terminal' });
  const afterTerminal = runtime.snapshot().fields;

  assertClose(afterTerminal.interaction_need, mergeInteractionDose(beforeTerminal.interaction_need, 0.194242));
});

test('a new identified drag retires an unfinished one without inheriting rapid or yarn feedback', () => {
  const r = createProbe();
  const drag = (phase, activityId, extra) => r.dispatchReturnBallMove({
    reason: 'return-ball-drag-' + phase, activityId, ...extra,
  });
  drag('start', 'lost');
  drag('active', 'lost', { interruptedYarn: true });
  r.observe('rapid_drag', { activityId: 'lost' });
  drag('start', 'next');
  const before = r.snapshot().fields;
  drag('motion', 'lost', { rapidDrag: true });
  drag('active', 'lost', { interruptedYarn: true });
  drag('end', 'lost', { pathDistancePx: 160 });
  assert.deepEqual(r.snapshot().fields, before);
  drag('active', 'next');
  drag('end', 'next', { pathDistancePx: 160 });
  assertClose(r.getState().fields.satiety, before.satiety - 4);
  assert.equal(r.getState().emotions.angry, 0);
  assert.equal(r.getState().recentCatInteractionTimes.length, 1);
  drag('cancel', 'lost', { pathDistancePx: 160 });
  assertClose(r.getState().fields.satiety, before.satiety - 4);
  assert.equal(r.getState().recentCatInteractionTimes.length, 1);
  drag('start', 'last');
  r.observe('rapid_drag', { activityId: 'last' });
  drag('end', 'last', { pathDistancePx: 160 });
  assert.equal(r.getState().emotions.angry, 14);
  assert.equal(r.getState().recentCatInteractionTimes.length, 2);
});

test('long holds retain a real yarn interruption through release or cancellation', () => {
  for (const source of ['return-ball', 'cat1-playground']) {
    for (const terminal of ['end', 'cancel']) {
      const r = createProbe();
      const drag = (phase, extra) => r.dispatchReturnBallMove({
        source, reason: 'return-ball-drag-' + phase, activityId: 'held', ...extra,
      });
      drag('start');
      drag('active', { interruptedYarn: true });
      r.advanceTime(12000);
      drag(terminal, { pathDistancePx: 160, durationMs: 12000 });
      assert.equal(r.getState().emotions.angry, 16);
      assert.equal(r.getState().recentCatInteractionTimes.length, 1);
      assertClose(r.getState().fields.satiety, 74);
    }
  }
});

test('drag costs and interaction use the starting tier regardless of demotion listener order', () => {
  for (const terminal of ['end', 'cancel']) {
    for (const source of ['return-ball', 'cat1-playground']) {
      const run = (first) => {
        const r = createProbe();
        r.tier('cat2');
        const send = type => r.mind.observe({
          type, source, tier: r.getState().tier, timestamp: r.getState().enteredAt,
          detail: { activityId: source, pathDistancePx: type === 'drag_start' ? 0 : 160, durationMs: 2200 },
        });
        send('drag_start');
        if (first) r.tier('cat1');
        send(terminal === 'end' ? 'drag_end' : 'drag_cancelled');
        if (!first) r.tier('cat1');
        assert.equal(r.getState().recentCatInteractionTimes.length, 1);
        assertClose(r.getState().fields.satiety, 78 - 3.9);
        assertClose(r.getState().fields.energy, 57.65 - 2.09);
        return r.snapshot().fields;
      };
      assert.deepEqual(run(true), run(false));
    }
  }
});

test('CAT3 drag settles travel before the CAT2 entry cap in either notification order', () => {
  for (const source of ['return-ball', 'cat1-playground']) {
    for (const demoteFirst of [false, true]) {
      const r = createProbe();
      r.tier('cat3');
      r.mind.observe({ type: 'sleep_feedback_done', tier: 'cat3', detail: { runId: 'deep' } });
      assertClose(r.getState().fields.energy, 65.9);
      const drag = type => r.mind.observe({
        type, source, tier: r.getState().tier,
        detail: { activityId: source, pathDistancePx: type === 'drag_start' ? 0 : 160, durationMs: 2200 },
      });
      drag('drag_start');
      if (demoteFirst) r.tier('cat2');
      drag('drag_end');
      if (!demoteFirst) r.tier('cat2');
      drag('drag_end');
      assertClose(r.getState().fields.energy, 57.65);
      assertClose(r.getState().fields.satiety, 78 - 2 - 3.9);
      assert.equal(r.getState().recentCatInteractionTimes.length, 1);
    }
  }
});

test('play settlement survives history rotation without rewarding cancelled or replayed activities', () => {
  for (const first of ['play_cancelled', 'cat1_local_play_cancelled', 'play_done', 'cat1_local_play_done']) {
    const r = createProbe();
    const detail = { activityId: 'held-play', playbackProgress: .3 };
    r.observe(first, detail);
    for (let i = 0; i < 81; i++) r.observe('global_user_activity');
    for (let i = 0; i < 50; i++) r.observe('play_cancelled', { activityId: 'other-' + i });
    r.tier('cat2');
    r.tier('cat1');
    const before = r.getState();
    const history = r.recentEvents();
    r.observe('play_done', detail);
    r.observe('cat1_local_play_done', detail);
    assert.deepEqual(r.getState().fields, before.fields);
    assert.deepEqual(r.getState().emotions, before.emotions);
    assert.deepEqual(r.recentEvents(), history);
    r.setCatActive(false);
    r.setCatActive(true);
    r.observe('play_done', detail);
    assert.equal(r.getState().emotions.happy, 34);
  }
});

test('ordinary drag uses the energy left after its path, once per gesture', () => {
  for (const source of ['ordinary-return', 'cat1-playground']) {
    const r = createProbe();
    for (let i = 0; i < 4; i++) r.mind.settleBodyActivity({
      activityId: 'walk-' + i, kind: 'walk', startedAt: 1000, pathDistancePx: 160,
    });
    const drag = { source, activityId: 'full-drag' };
    r.dispatchReturnBallMove({ ...drag, reason: 'return-ball-drag-start' });
    r.dispatchReturnBallMove({ ...drag, reason: 'return-ball-drag-active' });
    const before = r.snapshot().fields;
    const end = { ...drag, reason: 'return-ball-drag-end', pathDistancePx: 160, durationMs: 2200 };
    r.dispatchReturnBallMove(end);
    const after = r.snapshot().fields;
    assert.ok(after.energy < before.energy);
    assertClose(after.energy, 55.72633);
    const sensitivity = 0.2579 + (1 - 0.2579) * Math.min(1, after.energy / 60);
    assertClose(after.interaction_need, mergeInteractionDose(before.interaction_need, 0.194242 * sensitivity));
    r.dispatchReturnBallMove(end);
    assert.deepEqual(r.snapshot().fields, after);
  }
});

test('ordinary and Playground pending presses leave every need unchanged', () => {
  const outcomes = ['ordinary-return', 'cat1-playground'].map(source => {
    const runtime = createProbe();
    const before = runtime.snapshot().fields;
    runtime.dispatchReturnBallMove({ source, reason: 'return-ball-drag-start', activityId: 'pending-press' });
    runtime.dispatchReturnBallMove({ source, reason: 'return-ball-drag-cancel', activityId: 'pending-press',
      pathDistancePx: 0, displacementPx: 0, durationMs: 150, dragCancelled: true });
    const after = runtime.snapshot().fields;
    assert.deepEqual(after, before);
    assert.deepEqual(Array.from(runtime.getState().recentCatInteractionTimes), []);
    return after;
  });
  assert.deepEqual(outcomes[0], outcomes[1]);
});

test('NEKO-PC return-ball phases enter the shared Cat Mind scoring path', () => {
  const runtime = createProbe();
  const before = runtime.snapshot();
  const activityId = 'neko-pc-return-drag:1';

  runtime.dispatchReturnBallMove({
    source: 'neko-pc',
    reason: 'return-ball-drag-start',
    activityId,
  });
  runtime.dispatchReturnBallMove({
    source: 'neko-pc',
    reason: 'return-ball-drag-active',
    activityId,
  });
  runtime.dispatchReturnBallMove({
    source: 'neko-pc',
    reason: 'return-ball-drag-end',
    activityId,
    pathDistancePx: 160,
    displacementPx: 120,
    durationMs: 2200,
    dragCancelled: false,
  });

  const after = runtime.snapshot();
  const dragEvents = runtime.recentEvents().filter((event) => (
    event.type === 'drag_start' || event.type === 'drag_end'
  ));

  assert.deepEqual(dragEvents.map((event) => event.type), ['drag_start', 'drag_end']);
  assert.equal(dragEvents[0].detail.source, 'neko-pc');
  assert.equal(dragEvents[1].detail.activityId, activityId);
  assert.ok(after.fields.satiety < before.fields.satiety);
  const walk = createProbe();
  walk.mind.settleBodyActivity({ activityId: 'walk', kind: 'walk', pathDistancePx: 160, startedAt: 1000 });
  assertClose(walk.getState().fields.energy, before.fields.energy - 4.7214);
  assertClose(after.fields.energy, 74.61193);
  assertClose(after.fields.energy, walk.getState().fields.energy);
  assert.ok(after.fields.interaction_need > before.fields.interaction_need);
  assert.ok(after.scores.cat1_play_yarn > before.scores.cat1_play_yarn);
  assert.ok(after.scores.cat1_small_move > before.scores.cat1_small_move);
  assert.deepEqual(after.intents, {}, 'ordinary desktop drag must not become an action command');
  assert.equal(runtime.requests.length, 0, 'desktop observations must still respect provider rejection');
});

test('the clock splits a tier change once and only credits measured rest', () => {
  const r = createProbe();
  r.advanceTime(60000);
  r.tick();
  assertClose(r.getState().fields.satiety, 77.45);
  assertClose(r.getState().fields.energy, 78.82113);
  assertClose(r.getState().fields.interaction_need, 24.5156);
  r.advanceTime(10000);
  r.rest(false);
  assertClose(r.getState().fields.energy, 78.82113 - .5122/6);
  r.advanceTime(10000);
  r.tier('cat2');
  r.rest(true);
  r.advanceTime(10000);
  r.tick();
  assertClose(r.getState().fields.satiety, 77.45 - 0.55/3 - .45/6);
  assertClose(r.getState().fields.energy, 57.65 - .9185/6);
  assertClose(r.getState().fields.interaction_need, 24.5156 + 2.5156/3 + .767/6);
  r.tier('cat3');
  r.rest(false);
  r.advanceTime(50 * 60000);
  r.rest(true);
  r.tick();
  assertClose(r.getState().fields.energy, 40.6 - .5945 * 50);
  assertClose(r.getState().fields.satiety, 77.45 - 0.55/3 - .45/6 - 15);
  r.advanceTime(5 * 60000);
  r.tick();
  assertClose(r.getState().fields.energy, 40.6 - .5945 * 50 - .5445 * 5);
  r.setCatActive(false);
  r.setCatActive(true);
  assert.deepEqual(r.snapshot().fields, { satiety: 78, energy: 79.33333, interaction_need: 22 });
});

test('CAT1 recovers from exhaustion only while settled, including partial intervals', () => {
  const r = createProbe();
  for (let i = 0; i < 17; i++) r.mind.settleBodyActivity({
    activityId: 'walk-' + i, kind: 'walk', startedAt: 1000, pathDistancePx: 160,
  });
  assert.equal(r.getState().fields.energy, 0);
  r.rest(false);
  r.advanceTime(30000);
  r.tick();
  assert.equal(r.getState().fields.energy, 0);
  r.advanceTime(15000);
  r.rest(true);
  r.advanceTime(15000);
  r.tick();
  const recovered = 7.9024 * (1 - Math.exp(-0.125 / 4));
  assertClose(r.getState().fields.energy, recovered);
  r.rest(false);
  r.advanceTime(15000);
  r.tick();
  assertClose(r.getState().fields.energy, recovered - .5622 / 4);
  r.advanceTime(15000);
  r.tick();
  assert.equal(r.getState().fields.energy, 0);
  assert.equal(r.requests.length, 0);
});

test('CAT1 delayed ticks cross the recovery threshold without overshooting or double credit', () => {
  const delayed = createProbe(), regular = createProbe();
  delayed.advanceTime(180 * 60000);
  delayed.tick();
  for (let i = 0; i < 360; i++) {
    regular.advanceTime(30000);
    regular.tick();
  }
  const energy = delayed.getState().fields.energy;
  assert.ok(energy > 7.9024 && energy < 8);
  assertClose(energy, regular.getState().fields.energy);
});

test('bounded feedback, path length, real cancellation and owner identity', () => {
  const r = createProbe();
  r.observe('cat_hover_reaction');
  r.observe('cat_hover_reaction');
  assertClose(r.getState().fields.interaction_need, 22.926269344);
  const cancelled = runScenario([{type: 'drag_start'}, {type: 'drag_cancelled',
    detail: {activityId: 'cancelled', pathDistancePx: 80}}]);
  assertClose(cancelled.after.fields.satiety, 76);
  assertClose(cancelled.after.fields.energy, 76.97263);
  assertClose(cancelled.after.fields.interaction_need, mergeInteractionDose(mergeInteractionDose(22, 0.01), .012));
  r.observe('drag_end', { activityId: 'long', pathDistancePx: 1600, displacementPx: 0 });
  r.observe('drag_cancelled', { activityId: 'long', pathDistancePx: 1600 });
  assert.equal(r.getState().fields.satiety, 74);
  assertClose(r.getState().fields.energy, 74.51193);
  const activity = { activityId: 'stretch', kind: 'stretch', completed: true, startedAt: 1000 };
  r.mind.settleBodyActivity(activity);
  r.observe('cat1_stretch_done_near_chat', activity);
  const after = r.snapshot().fields;
  r.observe('cat1_stretch_done_near_chat', activity);
  assert.deepEqual(r.snapshot().fields, after);
  assertClose(after.satiety, 74);
  assertClose(after.energy, 72.70663);
  r.mind.settleBodyActivity({activityId: 'hiss', kind: 'stretch', playbackProgress: .5, startedAt: 1000});
  assertClose(r.getState().fields.energy, 71.80398);
  assertClose(r.getState().fields.satiety, 74);
  assert.equal(r.getState().fields.interaction_need, after.interaction_need);
});

test('numeric acceptance examples and reference base scores', () => {
  for (const [type, detail, expected] of [
    ['cat_local_text_received', { requestId: 'text' }, [78, 79.33333, 32.074302784]],
    ['thought_bubble_pop', {}, [78, 79.33333, 15.84]],
    ['play_done', {}, [72.0391, 70.63263, 4]],
    ['play_cancelled', { playbackProgress: .75 }, [73.529325, 72.807805, 22]],
    ['eat_done', {}, [100, 91.44503, 22.0885]],
    ['social_ping_done', {}, [78, 78.72913, 0]],
    ['small_move_done', {}, [78, 79.06653, 17.0593]],
  ]) {
    const actual = Object.values(runScenario([{type, detail}]).after.fields);
    expected.forEach((value, i) => assertClose(actual[i], value));
  }
  for (const [tier, expected] of [['cat2', 77.67], ['cat3', 65.9]]) {
    const r = createProbe();
    r.tier(tier);
    const done = { type: 'sleep_feedback_done', tier, detail: {runId: tier} };
    r.mind.observe(done);
    r.mind.observe(done);
    assert.equal(r.getState().fields.satiety, 76);
    assertClose(r.getState().fields.energy, expected);
    assertClose(r.getState().fields.interaction_need, 22 + 4 / 3);
  }
  const scores = createProbe().mind.getDebugSnapshot().actionScores;
  const names = ['cat1_social_ping','cat1_small_move','cat1_play_yarn','cat1_eat_snack','cat2_nap_feedback','cat3_sleep_feedback'];
  const bases = [35.38, 52.22, 51.71, 33.79, 38.69, 50.69];
  names.forEach((id, i) => assertClose(scores.find(s => s.actionId === id).baseScore, bases[i]));
});

test('completed activities settle only their own share of interaction', () => {
  const reports = ['small_move_done', 'play_done', 'cat1_local_play_done', 'eat_done', 'social_ping_done'];
  for (const type of reports) {
    const r = createProbe();
    for (let i = 1; i <= 2; i++) r.observe('cat_local_text_received', { requestId: 'chat-' + i });
    const before = r.snapshot().fields;
    r.observe(type, { activityId: 'episode', pathDistancePx: 160, durationMs: 2200, playbackProgress: 1 });
    const after = r.snapshot().fields;
    assert.deepEqual(Object.keys(after).sort(), ['energy', 'interaction_need', 'satiety']);
    if (type === 'social_ping_done') {
      assert.ok(after.interaction_need < before.interaction_need);
      assert.equal(after.satiety, before.satiety);
    } else {
      const change = type === 'eat_done' ? 0.0885 : type === 'small_move_done' ? -4.9407 : -Math.min(28.3359, Math.max(18, before.interaction_need - 24.3918));
      assertClose(after.interaction_need, Math.max(0, before.interaction_need + change));
      if (type === 'eat_done') {
        assert.ok(after.satiety > before.satiety);
        assert.ok(after.energy > before.energy);
      } else {
        assert.ok(after.satiety < before.satiety);
        assert.ok(after.energy < before.energy);
      }
    }
    assert.deepEqual(r.snapshot().intents, {});
  }
});

test('reply and activity feedback interfere less in both directions after two messages', () => {
  // Start every probe with the same two accepted messages. Raw need scores
  // isolate the feedback from cadence, action intents and provider access.
  function finish(type) {
    const r = createProbe();
    r.observe('cat_local_text_received', { requestId: 'one' });
    r.observe('cat_local_text_received', { requestId: 'two' });
    const read = () => {
      const scores = r.mind.getDebugSnapshot().actionScores;
      return ['cat1_social_ping', 'cat1_small_move', 'cat1_play_yarn'].map(id =>
        scores.find(item => item.actionId === id).baseScore);
    };
    const before = read();
    r.observe(type, { activityId: 'episode', pathDistancePx: 160, durationMs: 2200, playbackProgress: 1 });
    return read().map((score, i) => Math.round(100 * (before[i] - score)) / 100);
  }

  const [replyAfterReply, moveAfterReply, playAfterReply] = finish('social_ping_done');
  const [replyAfterMove] = finish('small_move_done');
  const [replyAfterPlay, , playAfterPlay] = finish('play_done');
  assert.deepEqual(finish('cat1_local_play_done'), finish('play_done'));

  // The previous shared feedback reduced these scores by 9.45, 14.79,
  // 7.40 and 10.38 points respectively on this exact input.
  assert.ok(0 <= moveAfterReply && moveAfterReply < 9.45);
  assert.ok(0 <= playAfterReply && playAfterReply < 14.79);
  assert.ok(replyAfterMove < 7.40);
  assert.ok(replyAfterPlay < 10.38);
  assert.ok(replyAfterReply > replyAfterPlay);
  assert.ok(playAfterPlay > playAfterReply);

  // Cancel at the same distance or playback fraction to subtract the physical cost.
  const [replyAfterCancelledMove] = finish('small_move_cancelled');
  const [replyAfterCancelledPlay] = finish('play_cancelled');
  assert.ok(replyAfterMove >= replyAfterCancelledMove);
  assert.ok(replyAfterPlay >= replyAfterCancelledPlay);
  assert.ok(replyAfterMove - replyAfterCancelledMove < 4.99);
  assert.ok(replyAfterPlay - replyAfterCancelledPlay < 7.36);
});

test('normal CAT1 rest and chat keep their original rates above the fatigue ranges', () => {
  const r = createProbe();
  r.advanceTime(90 * 60000);
  r.tick();
  const before = r.getState().fields;
  assertClose(before.energy, 79.33333 - 90 * 0.5122);
  r.mind.observe({ type: 'cat_local_text_received', detail: { requestId: 'normal' } });
  const dose = 0.109828 * (1 + 0.018 * (60 - before.energy));
  assertClose(r.getState().fields.interaction_need, mergeInteractionDose(before.interaction_need, dose));
});

test('local text reads energy at receipt without changing the tick or charging twice', () => {
  const r = createProbe();
  for (let i = 0; i < 4; i++) r.mind.settleBodyActivity({
    activityId: 'walk-' + i, kind: 'walk', startedAt: 1000, pathDistancePx: 160,
  });
  r.advanceTime(30000);
  r.tick();
  const before = r.snapshot().fields;
  assert.ok(before.energy > 60);
  r.advanceTime(25000);
  r.mind.observe({ type: 'cat_local_text_received', detail: { requestId: 'between-ticks' } });
  const energy = before.energy - 0.5122 * 25 / 60;
  assert.ok(energy < 60);
  assertClose(r.getState().fields.energy, before.energy);
  assertClose(r.getState().fields.interaction_need,
    mergeInteractionDose(before.interaction_need, 0.109828 * (1 + 0.018 * (60 - energy))));
  r.advanceTime(5000);
  r.tick();
  assertClose(r.getState().fields.energy, before.energy - 0.5122 / 2);
});

test('chat raises reply scores without refilling an exhausted cat', () => {
  for (const walks of [13, 15, 18]) {
    const r = createProbe();
    for (let i = 0; i < walks; i++) r.mind.settleBodyActivity({
      activityId: 'walk-' + i, kind: 'walk', startedAt: 1000, pathDistancePx: 160,
    });
    const scores = () => Object.fromEntries(r.mind.getDebugSnapshot().actionScores.map(
      action => [action.actionId, action.baseScore]
    ));
    const before = r.snapshot().fields;
    const initial = scores();
    assert.ok(before.energy < 20);
    let demand = before.interaction_need;
    const dose = 0.109828 * (0.4 + 0.0492 * before.energy);
    for (let i = 0; i < 5; i++) {
      r.mind.observe({ type: 'cat_local_text_received', detail: { requestId: 'chat-' + i } });
      demand = mergeInteractionDose(demand, dose);
    }
    assertClose(r.snapshot().fields.interaction_need, demand);
    const after = r.snapshot().fields;
    assert.equal(after.energy, before.energy);
    assert.ok(after.interaction_need > before.interaction_need);
    const current = scores();
    const replyGain = current.cat1_social_ping - initial.cat1_social_ping;
    assert.ok(replyGain > 0);
    for (const [id, threshold] of [['cat1_small_move', 51], ['cat1_play_yarn', 52]]) {
      assert.ok(Math.abs(current[id] - initial[id]) < replyGain);
      assert.ok(current[id] < threshold);
    }
    r.observe('social_ping_done');
    assertClose(r.getState().fields.interaction_need, after.interaction_need - 29.0526);
  }
});

test('deep sleep can finish restoring energy after a meal', () => {
  const r = createProbe();
  r.observe('eat_done');
  r.tier('cat2');
  r.tier('cat3');
  assertClose(r.getState().fields.energy, 40.6);
  // Keep satiety high throughout. Replaying a completed run cannot speed up recovery.
  const initialSatiety = r.getState().fields.satiety;
  const energy = [65.9, 91.2, 96.95, 100];
  energy.forEach((expected, i) => {
    const result = { type: 'sleep_feedback_done', tier: 'cat3', detail: { runId: 'deep-' + i } };
    r.mind.observe(result);
    r.mind.observe(result);
    assertClose(r.getState().fields.energy, expected);
    assertClose(r.getState().fields.satiety, initialSatiety - 2 * (i + 1));
  });
});

test('mood changes only appearance and never starts a runner or adjusts need scores', () => {
  const r = createProbe();
  const snapshot = () => ({...r.mind.getState().emotions});
  const before = r.snapshot(), events = r.recentEvents();
  assert.deepEqual(snapshot(), {happy: 10, angry: 0, sad: 0});
  r.mind.recordCatImpact(1700);
  assert.deepEqual(snapshot(), {happy: 10, angry: 0, sad: 0});
  r.mind.recordCatImpact(1875);
  assert.deepEqual(snapshot(), {happy: 5.5, angry: 0, sad: 7.5});
  assert.equal(r.mind.getAppearanceState().name, 'happy');
  for (const variant of ['sad', 'sad_2', 'cry']) {
    r.mind.recordCatImpact(2400);
    assert.equal(r.mind.getAppearanceState().sadVariant, variant);
    assert.deepEqual(r.snapshot(), before);
  }
  assert.deepEqual(r.recentEvents(), events);
  assert.equal(r.requests.length, 0);
  r.advanceTime(50 * 60000);
  r.tick();
  assert.deepEqual(snapshot(), {happy: 0, angry: 0, sad: 0});
  assert.equal(r.mind.getAppearanceState().name, 'happy');
  r.observe('cat_local_text_received', { requestId: 'chat' });
  r.observe('cat_local_text_received', { requestId: 'chat' });
  assert.deepEqual(snapshot(), {happy: 24, angry: 0, sad: 0});
  assert.equal(r.mind.getAppearanceState().name, 'happy');
  r.observe('play_cancelled', {playbackProgress: .75});
  assert.deepEqual(snapshot(), {happy: 24, angry: 0, sad: 0});
});

test('happy is the only default and elapsed time leaves it unchanged at every tier', () => {
  const r = createProbe();
  const initial = {name: 'happy', sadVariant: ''};
  assert.deepEqual({...r.mind.getAppearanceState()}, initial);
  r.observe('cat_local_text_received', {requestId: 'first'});
  for (const tier of ['cat1', 'cat2', 'cat3']) {
    r.tier(tier);
    r.advanceTime(10 * 60000);
    r.tick();
    assert.deepEqual({...r.getState().emotions}, {happy: 34, angry: 0, sad: 0});
    assert.deepEqual({...r.getState().appearance}, initial);
  }
  r.mind.recordCatImpact(2400);
  assert.equal(r.getState().appearance.name, 'sad');
  r.advanceTime(3 * 60000);
  r.tick();
  assert.deepEqual({...r.getState().emotions}, {happy: 16, angry: 0, sad: 0});
  assert.deepEqual({...r.getState().appearance}, initial);
  assert.equal(r.requests.length, 0);
});

test('time alone cannot turn anger into sadness, including a tie at the threshold', () => {
  const r = createProbe();
  r.observe('drag_start', {activityId: 'shake'});
  r.observe('rapid_drag', {activityId: 'shake'});
  r.observe('drag_end', {activityId: 'shake', pathDistancePx: 160});
  r.mind.recordYarnInteraction(true);
  r.mind.recordCatImpact(2400);
  assert.deepEqual({...r.getState().emotions}, {happy: 0, angry: 30, sad: 30});
  r.advanceTime(89999);
  r.tick();
  assert.equal(r.getState().emotions.angry, 20);
  assertClose(r.getState().emotions.sad, 20);
  assert.equal(r.getState().appearance.name, 'angry');
  r.advanceTime(1);
  r.tick();
  assert.equal(r.getState().appearance.name, 'happy');
  assert.equal(r.requests.length, 0);
});

test('rapid drag and a real interruption use exactly one terminal vector after effort', () => {
  for (const [distance, interrupt, expected, tired] of [
    [0, true, [10, 0, 0]], [160, false, [2, 14, 0]], [160, true, [2, 16, 0]],
    [1600, true, [2, 16, 0]], [1600, false, [2, 14, 0]],
    [160, true, [2, 16, 0], true], [160, false, [2, 16, 0], true],
  ]) {
    const r = createProbe();
    if (tired) {
      // Cross E=20 on this gesture. A simultaneous interruption must not stack.
      for (let i = 0; i < 12; i++) r.mind.settleBodyActivity({
        activityId: 'walk-' + i, kind: 'walk', startedAt: 1000, pathDistancePx: 160,
      });
      assert.ok(r.getState().fields.energy > 20);
    }
    const move = (reason, detail) => r.dispatchReturnBallMove({activityId: 'cat', reason, ...detail});
    move('return-ball-drag-start');
    move('return-ball-drag-active', {interruptedYarn: interrupt});
    move('return-ball-drag-motion', {rapidDrag: true});
    move('return-ball-drag-end', {pathDistancePx: distance});
    const actual = Object.values(r.getState().emotions);
    move('return-ball-drag-cancel', {pathDistancePx: distance});
    // The duplicate advances the test clock 1ms. Only residual decay applies.
    assertClose(r.getState().emotions.angry, Math.max(0, actual[1] - 0.002));
    expected.forEach((value, i) => assert.ok(Math.abs(actual[i] - value) < .001));
    assertClose(r.getState().fields.energy, tired ? 17.95513 : distance ? 74.61193 : 79.33333);
    assert.equal(r.getState().appearance.name, 'happy');
  }
});

test('repeated rapid drags cost real energy and can reach the tired drag response', () => {
  const r = createProbe();
  r.rest(false);
  let tiredDrags = 0;
  for (let i = 0; i < 200 && tiredDrags < 5; ++i) {
    const activityId = 'rapid-' + i;
    const energy = r.getState().fields.energy;
    r.observe('drag_start', {activityId});
    r.observe('rapid_drag', {activityId});
    r.advanceTime(400);
    r.observe('drag_end', {activityId, durationMs: 400, pathDistancePx: 160});
    const after = r.getState();
    assert.ok(after.fields.energy <= energy);
    if (after.fields.energy <= 20) {
      if (tiredDrags === 0) {
        assert.equal(after.emotions.angry, 100);
        assert.equal(after.emotions.sad, 0);
      }
      ++tiredDrags;
    }
  }
  assert.equal(tiredDrags, 5);
  assert.equal(r.getState().appearance.name, 'angry');
  assert.equal(r.requests.length, 0);
});

test('rapid drag fatigue includes drain accrued since the last clock tick', () => {
  const r = createProbe();
  r.rest(false);
  for (let i = 0; i < 11; i++) r.mind.settleBodyActivity({
    activityId: 'walk-' + i, kind: 'walk', startedAt: 1000, pathDistancePx: 160,
  });
  r.mind.settleBodyActivity({ activityId: 'walk-partial', kind: 'walk', startedAt: 1000, pathDistancePx: 85 });
  r.observe('drag_start', { activityId: 'slow-rapid' });
  r.observe('rapid_drag', { activityId: 'slow-rapid' });
  r.advanceTime(20000);
  r.observe('drag_end', { activityId: 'slow-rapid', durationMs: 20000, pathDistancePx: 160 });
  // The stored post-path energy is still above 20; the 20s drain is not synced yet.
  assert.ok(r.getState().fields.energy > 20);
  assert.equal(r.getState().emotions.angry, 16);
  r.rest(true);
  assert.ok(r.getState().fields.energy <= 20);
});

test('one play activity has one terminal across local and scheduler reports, including cancellation', () => {
  for (const first of ['play_done', 'cat1_local_play_done', 'play_cancelled', 'cat1_local_play_cancelled']) {
    const r = createProbe();
    const detail = { activityId: 'one-play', playbackProgress: .5 };
    r.observe(first, detail);
    const settled = r.getState();
    if (first.endsWith('cancelled')) assert.equal(settled.emotions.happy, 10);
    else assert.equal(settled.emotions.happy, 34);
    for (const alias of ['play_done', 'cat1_local_play_done', 'play_cancelled', 'cat1_local_play_cancelled']) {
      r.observe(alias, detail);
      assert.deepEqual(r.getState().fields, settled.fields, first + ' then ' + alias);
      assert.deepEqual(r.getState().emotions, settled.emotions);
      assert.equal(r.getState().recentEventCount, settled.recentEventCount);
    }
    r.observe('play_done', { activityId: 'another-play' });
    assert.ok(r.getState().fields.energy < settled.fields.energy);
  }
});

test('late play, yarn, and drag reports are inert after re-entry, even with a new event id', () => {
  const r = createProbe();
  const old = r.getState().enteredAt + 1;
  r.setCatActive(false);
  r.advanceTime(500);
  r.setCatActive(true);
  const before = r.getState();
  for (const type of ['drag_start', 'rapid_drag', 'drag_end', 'cat1_local_play_done', 'play_done',
    'chat_yarn_drag_completed']) {
    r.observe(type, { activityId: 'old-' + type, pathDistancePx: 100, userInitiated: true,
      interruptedYarn: true, endedNearCat: true }, old);
  }
  r.mind.recordYarnInteraction(true, old);
  assert.deepEqual(r.getState().fields, before.fields);
  assert.deepEqual(r.getState().emotions, before.emotions);
  assert.equal(r.getState().recentEventCount, before.recentEventCount);
  assert.deepEqual(r.snapshot().intents, {});
});

test('taking an owned ball never invites play, but dragging it away still revokes an offer', () => {
  const r = createProbe();
  const drag = (sessionId, detail) => r.observe('chat_yarn_drag_completed', {
    sessionId, userInitiated: true, endedNearCat: true, playable: true, pathDistancePx: 40, ...detail,
  });
  drag('interrupted', { interruptedYarn: true });
  assert.equal(r.getState().emotions.angry, 16);
  assert.deepEqual(r.snapshot().intents, {});
  assert.equal(r.getState().recentCatInteractionTimes.length, 0);
  drag('offer', {});
  assert.ok(r.snapshot().intents.cat1_play_yarn);
  drag('away', { interruptedYarn: true, endedNearCat: false, startDistanceToCatPx: 5, endDistanceToCatPx: 45 });
  assert.deepEqual(r.snapshot().intents, {});
});

test('only a playable offer or taking the owned yarn affects mood, never cat travel', () => {
  const r = createProbe();
  const offer = (sessionId, detail) => r.observe('chat_yarn_drag_completed', {
    sessionId, userInitiated: true, endedNearCat: true, pathDistancePx: 40, ...detail,
  });
  offer('blocked', { playable: false });
  assert.equal(r.getState().emotions.happy, 10);
  offer('yes', { playable: true });
  offer('yes', { playable: true });
  assert.ok(Math.abs(r.getState().emotions.happy - 14) < .001);
  offer('taken', {interruptedYarn: true, playable: true});
  assert.equal(r.getState().emotions.angry, 16);
  assert.equal(r.getState().emotions.sad, 0);
  assert.deepEqual(r.snapshot().fields, { satiety: 78, energy: 79.33333, interaction_need: 22 });
});

test('equal emotion scores resolve to anger then sadness, with no extra action request', () => {
  const r = createProbe();
  for (let i = 0; i < 4; i++) r.mind.recordCatImpact(2400);
  for (let i = 0; i < 7; i++) r.mind.recordYarnInteraction(true);
  assert.deepEqual({...r.mind.getState().emotions}, { happy: 0, angry: 100, sad: 100 });
  assert.equal(r.mind.getAppearanceState().name, 'angry');
  assert.equal(r.requests.length, 0);

  const other = createProbe();
  other.mind.recordCatImpact(2050);
  other.mind.recordCatImpact(2050);
  other.mind.recordCatImpact(1700 + 700 * 2 / 30);
  other.observe('cat_local_text_received', {requestId: 'reassure'}, other.getState().enteredAt);
  const {happy, sad} = other.getState().emotions;
  assert.equal(happy, 24);
  assert.equal(sad, happy);
  assert.equal(other.mind.getAppearanceState().name, 'sad');
});

test('impact thresholds include ties, preserve fractional scores and choose the initial recovery span', () => {
  for (const [hits, extraJ, peak, variant, seconds] of [
    [1, 1910, 39, 'sad', 90], [1, 1700 + 700 / 3, 40, 'sad_2', 180],
    [2, 1910, 69, 'sad_2', 180], [2, 1700 + 700 / 3, 70, 'cry', 360],
    [0, 2225, 22.5, 'sad', 90],
  ]) {
    const r = createProbe();
    for (let i = 0; i < hits; ++i) r.mind.recordCatImpact(2400);
    r.mind.recordCatImpact(extraJ);
    assert.equal(r.getState().emotions.sad, peak);
    assert.equal(r.mind.getAppearanceState().sadVariant, variant);
    r.advanceTime(seconds * 1000 - 1);
    assert.equal(r.mind.getAppearanceState().name, 'sad');
    r.advanceTime(1);
    assert.equal(r.mind.getAppearanceState().name, 'happy');
    assert.equal(r.getState().emotions.sad, 19 + peak % 1);
  }
});

test('emotion time is measured from the last hit, independent of reads, ticks and tier', () => {
  for (const [hits, seconds, variant] of [[1, 90, 'sad'], [2, 180, 'sad_2'], [3, 360, 'cry']]) {
    const r = createProbe();
    for (let i = 0; i < hits; i++) r.mind.recordCatImpact(2400);
    assert.equal(r.mind.getAppearanceState().sadVariant, variant);
    r.advanceTime(seconds * 500);
    const middle = hits * 30 - Math.floor((hits * 30 - 19) / 2);
    assert.equal(r.getState().emotions.sad, middle);
    r.tick();
    r.tier('cat2');
    r.mind.recordCatImpact(1700);
    assert.equal(r.mind.getDebugSnapshot().state.emotions.sad, middle);
    r.advanceTime(seconds * 500 - 1);
    assert.equal(r.getState().emotions.sad, 20);
    assert.equal(r.mind.getAppearanceState().sadVariant, 'sad');
    r.advanceTime(1);
    assert.equal(r.mind.getAppearanceState().name, 'happy');
    assert.equal(r.getState().emotions.sad, 19);
    r.advanceTime(9500);
    assert.equal(r.getState().emotions.sad, 0);
  }
});

test('reassurance retains the original fractional step and never restarts the clock', () => {
  for (const [elapsed, chats, remaining] of [[0, 1, 29], [30000, 1, 29], [0, 2, 5]]) {
    const r = createProbe();
    r.mind.recordCatImpact(2400);
    r.mind.recordCatImpact(2400);
    r.advanceTime(elapsed);
    for (let i = 0; i < chats; i++) r.observe('cat_local_text_received', {requestId: 'chat-' + i});
    const end = Math.ceil(180000 * remaining / 41);
    r.advanceTime(end - elapsed - chats - 1);
    assert.equal(r.mind.getAppearanceState().name, 'sad');
    r.advanceTime(1);
    assert.equal(r.mind.getAppearanceState().name, 'happy');
    r.advanceTime(1000);
    assert.ok(r.getState().emotions.sad < r.getState().emotions.happy - 2);
  }
});

test('chat caps happiness at 40, a new real impact renews the interval, and chat can end it', () => {
  const r = createProbe();
  for (let i = 0; i < 4; i++) r.observe('cat_local_text_received', {requestId: 'chat-' + i});
  assert.equal(r.getState().emotions.happy, 40);
  r.mind.recordCatImpact(2400);
  assert.deepEqual({...r.getState().emotions}, {happy: 22, angry: 0, sad: 30});
  r.advanceTime(89999);
  r.mind.recordCatImpact(2400);
  r.advanceTime(1);
  assert.equal(r.mind.getAppearanceState().sadVariant, 'sad_2');
  r.advanceTime(179999);
  assert.equal(r.mind.getAppearanceState().name, 'happy');
  r.advanceTime(10000);
  r.mind.recordCatImpact(2400);
  r.observe('cat_local_text_received', {requestId: 'comfort'});
  assert.deepEqual({...r.getState().emotions}, {happy: 24, angry: 0, sad: 22});
  assert.equal(r.mind.getAppearanceState().name, 'happy');
});

test('tier_changed only applies energy caps for CAT2 and CAT3, not none', () => {
  const fromCat1 = createProbe();
  assertClose(fromCat1.getState().fields.energy, 79.33333);
  fromCat1.tier('none');
  assert.equal(fromCat1.getState().tier, 'none');
  assertClose(fromCat1.getState().fields.energy, 79.33333);

  const fromCat2 = createProbe();
  fromCat2.tier('cat2');
  assert.equal(fromCat2.getState().tier, 'cat2');
  assertClose(fromCat2.getState().fields.energy, 57.65);

  fromCat2.tier('none');
  assert.equal(fromCat2.getState().tier, 'none');
  assertClose(fromCat2.getState().fields.energy, 57.65);

  fromCat2.tier('cat3');
  assert.equal(fromCat2.getState().tier, 'cat3');
  assertClose(fromCat2.getState().fields.energy, 40.6);
});
