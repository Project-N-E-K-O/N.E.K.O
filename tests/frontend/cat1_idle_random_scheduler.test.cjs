const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-cat-mind.js'), 'utf8');

class EventTargetLike {
  constructor() { this.listeners = new Map(); }
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }
  dispatchEvent(event) {
    for (const handler of (this.listeners.get(event.type) || []).slice()) handler.call(this, event);
    return true;
  }
}

class CustomEventLike {
  constructor(type, init = {}) {
    this.type = type;
    this.detail = init.detail || {};
  }
}

function cloneMath(random) {
  const result = {};
  for (const key of Object.getOwnPropertyNames(Math)) {
    Object.defineProperty(result, key, Object.getOwnPropertyDescriptor(Math, key));
  }
  Object.defineProperty(result, 'random', { value: random, configurable: true });
  return result;
}

function createRuntime(randomValues = [], semanticActionId = '', options = {}) {
  let now = 1000;
  let nextTimerId = 1;
  let randomCalls = 0;
  const timers = new Map();
  const requests = [];
  const providerCalls = [];
  const win = new EventTargetLike();
  win.setTimeout = (callback, delayMs = 0) => {
    const id = nextTimerId++;
    timers.set(id, { callback, dueAt: now + Math.max(0, Number(delayMs) || 0) });
    return id;
  };
  win.clearTimeout = (id) => timers.delete(id);
  win.setInterval = () => 1;
  win.clearInterval = () => {};
  const random = () => {
    const value = randomValues[randomCalls];
    randomCalls += 1;
    return value === undefined ? 0.99 : value;
  };
  const context = {
    window: win,
    CustomEvent: CustomEventLike,
    Date: { now: () => now },
    Math: cloneMath(random),
    console,
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context);
  if (Number.isFinite(options.autoLastInteractionAt)) {
    win.nekoAutoGoodbye = {
      getState: () => ({ lastInteractionAt: options.autoLastInteractionAt }),
    };
  }
  let sadAllowed = options.sadAllowed === true;
  let hissAllowed = options.hissAllowed !== false;
  let hissRejectReason = 'test_disabled';
  const gateOverrides = {};
  let semanticAllowed = options.deferSemanticProvider !== true;
  win.NekoCatMindActionProviders = {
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
        edgePeekActive: false,
        cat1PositionPresentationBusy: false,
        ...gateOverrides,
      };
    },
    dryRun(actionId) {
      providerCalls.push(actionId);
      const allowed = actionId === 'cat1_idle_random' ||
        actionId === 'cat2_idle_random' ||
        actionId === 'cat3_idle_random' ||
        (actionId === semanticActionId && semanticAllowed) ||
        (actionId === 'cat1_inactive_sad' && sadAllowed) ||
        (actionId === 'cat1_harass_hiss' && hissAllowed);
      return {
        allowed,
        reason: allowed ? 'allowed' : (actionId === 'cat1_harass_hiss' ? hissRejectReason : 'test_disabled'),
      };
    },
  };
  win.addEventListener('neko:cat-mind:action-request', (event) => requests.push(event.detail));

  const flush = () => {
    let remaining = 500;
    while (remaining-- > 0) {
      const due = [...timers.entries()]
        .filter(([, timer]) => timer.dueAt <= now)
        .sort((left, right) => left[1].dueAt - right[1].dueAt || left[0] - right[0])[0];
      if (!due) break;
      timers.delete(due[0]);
      due[1].callback();
    }
    assert.ok(remaining > 0, 'scheduler must stay bounded');
  };
  const observe = (type, detail = {}, source = 'test') => {
    now += 1;
    win.dispatchEvent(new CustomEventLike('neko:cat-mind:observation', {
      detail: { type, source, tier: 'cat1', timestamp: now, detail },
    }));
    flush();
  };
  const observeAt = (type, timestamp, detail = {}, source = 'test') => {
    win.dispatchEvent(new CustomEventLike('neko:cat-mind:observation', {
      detail: { type, source, tier: 'cat1', timestamp, detail },
    }));
    flush();
  };
  const tick = (elapsedMs = 30 * 1000) => {
    now += elapsedMs;
    observe('cat_elapsed', { elapsedMs }, 'cat-mind-clock');
  };
  now += Math.max(0, Number(options.entryDelayMs) || 0);
  win.dispatchEvent(new CustomEventLike('neko:cat-local-active-change', {
    detail: {
      active: true,
      source: options.autoLastInteractionAt == null ? 'manual-goodbye' : 'auto-goodbye',
      autoGoodbye: options.autoLastInteractionAt != null,
      timestamp: now,
    },
  }));
  flush();
  providerCalls.length = 0;

  return {
    win,
    requests,
    providerCalls,
    observe,
    observeAt,
    tick,
    flush,
    randomCalls: () => randomCalls,
    now: () => now,
    advance(ms) { now += ms; flush(); },
    setSadAllowed(value) { sadAllowed = value === true; },
    setHissAllowed(value, reason = 'test_disabled') { hissAllowed = value === true; hissRejectReason = reason; },
    setGate(name, value) { gateOverrides[name] = value; },
    pendingTimerDelays() { return [...timers.values()].map((timer) => timer.dueAt - now); },
    setSemanticAllowed(value) { semanticAllowed = value === true; },
    setTier(tier) {
      now += 1;
      win.dispatchEvent(new CustomEventLike('neko:cat-mind:observation', {
        detail: { type: 'tier_changed', source: 'test', tier, timestamp: now, detail: { tier } },
      }));
      flush();
    },
    globalActivity(source = 'pointerdown') {
      win.dispatchEvent(new CustomEventLike('neko:auto-goodbye:state-change', {
        detail: {
          type: 'user-interaction',
          source,
          timestamp: now,
          preserveVisualTierCountdown: true,
        },
      }));
      flush();
    },
  };
}

function startRequest(runtime, request, runId) {
  assert.equal(runtime.win.nekoCatMind.acknowledgeActionRequest({
    requestId: request.requestId,
    actionId: request.actionId,
    status: 'accepted',
    runId,
    timestamp: runtime.now(),
  }), true);
  assert.equal(runtime.win.nekoCatMind.getState().actionCooldowns[request.actionId], undefined,
    'accepted alone must not start the cooldown');
  assert.equal(runtime.win.nekoCatMind.acknowledgeActionRequest({
    requestId: request.requestId,
    actionId: request.actionId,
    status: 'started',
    runId,
    timestamp: runtime.now(),
  }), true);
}

function finishRequest(runtime, request, runId) {
  runtime.win.dispatchEvent(new CustomEventLike('neko:cat-mind:action-result', {
    detail: {
      actionId: request.actionId,
      result: 'done',
      reason: `${request.actionId}-finished`,
      source: 'cat_mind',
      tier: request.tier,
      timestamp: runtime.now(),
      detail: { requestId: request.requestId, runId, actionKey: 'happy' },
    },
  }));
  runtime.flush();
}

test('idle random policy owns 20% of an eligible CAT1 clock tick before semantic candidates', () => {
  const runtime = createRuntime([0.199999], 'cat1_social_ping');
  runtime.tick(15 * 60 * 1000);

  assert.equal(runtime.requests.length, 1);
  assert.equal(runtime.requests[0].actionId, 'cat1_idle_random');
  assert.deepEqual(runtime.providerCalls, ['cat1_inactive_sad', 'cat1_idle_random'],
    'after the deterministic inactivity action is unavailable, a successful 20% roll owns the slot before semantic dry-runs');
  assert.equal(runtime.randomCalls(), 1);
});

test('20% boundary miss leaves the same clock tick to existing Cat Mind candidates', () => {
  const runtime = createRuntime([0.20], 'cat1_social_ping');
  runtime.tick(15 * 60 * 1000);

  assert.equal(runtime.requests.length, 1);
  assert.equal(runtime.requests[0].actionId, 'cat1_social_ping');
  assert.equal(runtime.providerCalls[0], 'cat1_inactive_sad');
  assert.equal(runtime.providerCalls[1], 'cat1_idle_random');
  assert.ok(runtime.providerCalls.includes('cat1_social_ping'));
  assert.equal(runtime.randomCalls(), 1);
});

test('five-minute hard cooldown starts only at started and blocks both provider and chance rolls', () => {
  const runtime = createRuntime([0.1, 0.1]);
  runtime.tick();
  const first = runtime.requests[0];
  assert.equal(first.actionId, 'cat1_idle_random');
  startRequest(runtime, first, 'idle-random-run-1');
  assert.equal(
    runtime.win.nekoCatMind.getState().actionCooldowns.cat1_idle_random.fullCooldownMs,
    5 * 60 * 1000,
  );
  finishRequest(runtime, first, 'idle-random-run-1');

  const idleProviderCallsAfterStart = runtime.providerCalls.filter(
    (actionId) => actionId === 'cat1_idle_random',
  ).length;
  const randomCallsAfterStart = runtime.randomCalls();
  runtime.tick(4 * 60 * 1000);
  assert.equal(runtime.requests.length, 1);
  assert.equal(
    runtime.providerCalls.filter((actionId) => actionId === 'cat1_idle_random').length,
    idleProviderCallsAfterStart,
    'hard cooldown is checked before random-library provider work',
  );
  assert.equal(runtime.randomCalls(), randomCallsAfterStart,
    'hard cooldown does not consume a chance roll');

  runtime.tick(60 * 1000);
  assert.equal(runtime.requests.length, 2);
  assert.equal(runtime.requests[1].actionId, 'cat1_idle_random');
  assert.equal(runtime.randomCalls(), randomCallsAfterStart + 1);
});

test('non-clock observations never roll the idle random library', () => {
  const runtime = createRuntime([0]);
  runtime.observe('cat_hover_reaction');
  assert.equal(runtime.requests.length, 0);
  assert.equal(runtime.randomCalls(), 0);
  assert.equal(runtime.providerCalls.includes('cat1_idle_random'), false);
});

test('CAT2 and CAT3 random entries use their own tick policy and keep separate cooldowns', () => {
  const runtime = createRuntime([0.1, 0.1, 0.1, 0.1]);
  runtime.setTier('cat2');
  runtime.tick();
  const cat2 = runtime.requests[0];
  assert.equal(cat2.actionId, 'cat2_idle_random');
  assert.equal(cat2.tier, 'cat2');
  assert.equal(runtime.providerCalls.includes('cat1_idle_random'), false);
  startRequest(runtime, cat2, 'cat2-visual-run');
  assert.equal(runtime.win.nekoCatMind.getState().actionCooldowns.cat2_idle_random.fullCooldownMs, 60 * 1000);
  const fieldsBeforeVisualDone = runtime.win.nekoCatMind.getState().fields;
  finishRequest(runtime, cat2, 'cat2-visual-run');
  assert.deepEqual(runtime.win.nekoCatMind.getState().fields, fieldsBeforeVisualDone);
  assert.equal(runtime.win.nekoCatMind.getState().activeAction, null);

  const rollsDuringCooldown = runtime.randomCalls();
  runtime.tick();
  assert.equal(runtime.requests.length, 1);
  assert.equal(runtime.randomCalls(), rollsDuringCooldown);
  runtime.tick();
  assert.equal(runtime.requests.length, 2);
  assert.equal(runtime.requests[1].actionId, 'cat2_idle_random');
  startRequest(runtime, runtime.requests[1], 'cat2-visual-run-2');
  finishRequest(runtime, runtime.requests[1], 'cat2-visual-run-2');

  runtime.setTier('cat3');
  runtime.tick(60 * 1000);
  const cat3 = runtime.requests[2];
  assert.equal(cat3.actionId, 'cat3_idle_random');
  assert.equal(cat3.tier, 'cat3');
  startRequest(runtime, cat3, 'cat3-visual-run');
  assert.equal(runtime.win.nekoCatMind.getState().actionCooldowns.cat3_idle_random.fullCooldownMs, 5 * 60 * 1000);
  finishRequest(runtime, cat3, 'cat3-visual-run');
  runtime.tick(4 * 60 * 1000);
  assert.equal(runtime.requests.length, 3);
  runtime.tick(60 * 1000);
  assert.equal(runtime.requests[3].actionId, 'cat3_idle_random');
});

test('sleep-tier chance miss leaves the scored sleep feedback and does not roll on interaction', () => {
  const runtime = createRuntime([0.2], 'cat2_nap_feedback', { deferSemanticProvider: true });
  runtime.setTier('cat2');
  runtime.observe('cat_hover_reaction');
  assert.equal(runtime.randomCalls(), 0);
  runtime.setSemanticAllowed(true);
  runtime.tick(15 * 60 * 1000);
  assert.equal(runtime.randomCalls(), 1);
  assert.equal(runtime.requests[0].actionId, 'cat2_nap_feedback');
});

test('completed CAT3 back can demote before its result without losing or duplicating the lifecycle', () => {
  const runtime = createRuntime([0.1, 0.1]);
  runtime.setTier('cat3');
  runtime.tick();
  const request = runtime.requests[0];
  startRequest(runtime, request, 'cat3-back-run');
  runtime.setTier('cat1');
  assert.equal(runtime.win.nekoCatMind.getState().activeAction.actionId, 'cat3_idle_random');
  finishRequest(runtime, request, 'cat3-back-run');
  assert.equal(runtime.win.nekoCatMind.getState().activeAction, null);
  assert.equal(runtime.win.nekoCatMind.getState().tier, 'cat1');
  assert.equal(runtime.requests.length, 1, 'tier change and completion do not launch a second action immediately');
  runtime.tick(60 * 1000);
  assert.equal(runtime.requests[1].actionId, 'cat1_idle_random');
});

test('public contract exposes the exact random policy', () => {
  const runtime = createRuntime();
  assert.equal(runtime.win.NekoCatMindContract.ACTION_IDS.CAT1_IDLE_RANDOM, 'cat1_idle_random');
  assert.equal(runtime.win.NekoCatMindContract.CAT1_IDLE_RANDOM_POLICY.tickChance, 0.20);
  assert.equal(runtime.win.NekoCatMindContract.CAT1_IDLE_RANDOM_POLICY.cooldownMs, 5 * 60 * 1000);
  assert.equal(runtime.win.NekoCatMindContract.IDLE_RANDOM_POLICY_BY_TIER.cat2.cooldownMs, 60 * 1000);
  assert.equal(runtime.win.NekoCatMindContract.IDLE_RANDOM_POLICY_BY_TIER.cat3.cooldownMs, 5 * 60 * 1000);
  assert.equal(runtime.win.NekoCatMindContract.ACTION_IDS.CAT1_INACTIVE_SAD, 'cat1_inactive_sad');
  assert.equal(runtime.win.NekoCatMindContract.CAT1_INACTIVE_SAD_POLICY.inactivityMs, 13 * 60 * 1000);
});

test('inactive sad uses the global idle anchor, owns the 13-minute CAT1 tick, and resets on standard activity', () => {
  const baseline = 1000;
  const runtime = createRuntime([], '', {
    autoLastInteractionAt: baseline,
    entryDelayMs: 10 * 60 * 1000,
    sadAllowed: true,
  });

  assert.equal(runtime.win.nekoCatMind.getState().clock.lastUserInteractionAt, baseline,
    'automatic CAT1 keeps the original global inactivity anchor');
  runtime.tick(3 * 60 * 1000);
  assert.equal(runtime.requests.length, 1);
  assert.equal(runtime.requests[0].actionId, 'cat1_inactive_sad');
  assert.deepEqual(runtime.providerCalls, ['cat1_inactive_sad']);
  assert.equal(runtime.randomCalls(), 0, 'the deterministic sad action does not consume the random-library roll');

  const request = runtime.requests[0];
  assert.equal(runtime.win.nekoCatMind.acknowledgeActionRequest({
    requestId: request.requestId,
    actionId: request.actionId,
    status: 'accepted',
    runId: 'inactive-sad-run-1',
    timestamp: runtime.now(),
  }), true);
  assert.equal(runtime.win.nekoCatMind.getState().cat1InactiveSadStartedForIdleEpisode, false,
    'accepted is not proof that the animation started');
  assert.equal(runtime.win.nekoCatMind.acknowledgeActionRequest({
    requestId: request.requestId,
    actionId: request.actionId,
    status: 'started',
    runId: 'inactive-sad-run-1',
    timestamp: runtime.now(),
  }), true);
  assert.equal(runtime.win.nekoCatMind.getState().cat1InactiveSadStartedForIdleEpisode, true);

  runtime.globalActivity('keydown');
  const state = runtime.win.nekoCatMind.getState();
  assert.equal(state.cat1InactiveSadStartedForIdleEpisode, false);
  assert.equal(state.clock.lastUserInteractionAt, runtime.now());
  assert.equal(runtime.requests.length, 1, 'activity resets the policy without creating another action request');
});

test('stale interaction observations cannot rewind or rearm the inactive-sad episode', () => {
  const baseline = 1000;
  const runtime = createRuntime([], '', {
    autoLastInteractionAt: baseline,
    entryDelayMs: 10 * 60 * 1000,
    sadAllowed: true,
  });
  runtime.tick(3 * 60 * 1000);
  const request = runtime.requests[0];
  startRequest(runtime, request, 'inactive-sad-stale-observation-run');

  runtime.observeAt('cat_hover_reaction', baseline - 1, {}, 'stale-hover');
  runtime.observeAt('cat_hover_reaction', baseline, {}, 'equal-hover');
  let state = runtime.win.nekoCatMind.getState();
  assert.equal(state.clock.lastUserInteractionAt, baseline);
  assert.equal(state.cat1InactiveSadStartedForIdleEpisode, true);

  runtime.observeAt('cat_hover_reaction', runtime.now() + 1, {}, 'fresh-hover');
  state = runtime.win.nekoCatMind.getState();
  assert.equal(state.clock.lastUserInteractionAt, runtime.now() + 1);
  assert.equal(state.cat1InactiveSadStartedForIdleEpisode, false);
});

test('inactive sad retries after provider rejection and only becomes one-shot after started', () => {
  const runtime = createRuntime([], '', {
    autoLastInteractionAt: 1000,
    entryDelayMs: 10 * 60 * 1000,
  });
  runtime.tick(3 * 60 * 1000);
  assert.equal(runtime.requests.length, 0);
  assert.equal(runtime.providerCalls.includes('cat1_inactive_sad'), true);
  assert.equal(runtime.win.nekoCatMind.getState().cat1InactiveSadStartedForIdleEpisode, false);

  runtime.setSadAllowed(true);
  runtime.tick();
  assert.equal(runtime.requests.length, 1);
  assert.equal(runtime.requests[0].actionId, 'cat1_inactive_sad');
});

// ---- CAT1 harassment hiss -------------------------------------------------

let harassGestureSeq = 0;
function harassDrag(runtime, { rapid = false } = {}) {
  harassGestureSeq += 1;
  const activityId = `harass-drag-${harassGestureSeq}`;
  runtime.observe('drag_start', { activityId });
  if (rapid) runtime.observe('rapid_drag', { activityId });
  runtime.observe('drag_end', { activityId, pathDistancePx: 220, durationMs: 600 });
}

function harassPoke(runtime) {
  runtime.observe('cat1_body_poke', { reason: 'cat1-body-poke' }, 'return-ball-contextmenu');
}

function hissRequests(runtime) {
  return runtime.requests.filter((request) => request.actionId === 'cat1_harass_hiss');
}

function harassLevel(runtime) {
  return runtime.win.nekoCatMind.getState().cat1HarassmentLevel;
}

function finishHiss(runtime, request, runId, result = 'done', reason = 'cat1-hiss-action-finished') {
  runtime.win.dispatchEvent(new CustomEventLike('neko:cat-mind:action-result', {
    detail: {
      actionId: request.actionId,
      result,
      reason,
      source: 'cat_mind',
      tier: 'cat1',
      timestamp: runtime.now(),
      detail: { requestId: request.requestId, runId, actionKey: 'hiss' },
    },
  }));
  runtime.flush();
}

test('harassment hiss contract exposes its exact policy', () => {
  const runtime = createRuntime();
  const contract = runtime.win.NekoCatMindContract;
  assert.equal(contract.ACTION_IDS.CAT1_HARASS_HISS, 'cat1_harass_hiss');
  assert.equal(contract.OBSERVATION_TYPES.CAT1_BODY_POKE, 'cat1_body_poke');
  const policy = contract.CAT1_HARASS_HISS_POLICY;
  assert.equal(policy.threshold, 5);
  assert.equal(policy.maxLevel, 10);
  assert.equal(policy.halfLifeMs, 20 * 1000);
  assert.equal(policy.cooldownMs, 90 * 1000);
  assert.deepEqual({ ...policy.weights }, { dragEnd: 1, dragCancelled: 0.5, rapidDrag: 1.5, bodyPoke: 1 });
});

test('a single poke, drag or rapid fling never makes the cat hiss', () => {
  for (const act of [
    (runtime) => harassPoke(runtime),
    (runtime) => harassDrag(runtime),
    (runtime) => harassDrag(runtime, { rapid: true }),
  ]) {
    const runtime = createRuntime();
    act(runtime);
    runtime.advance(1000);
    assert.equal(hissRequests(runtime).length, 0);
    assert.equal(runtime.providerCalls.includes('cat1_harass_hiss'), false,
      'below the threshold the hiss makes no provider dry-run');
    assert.ok(harassLevel(runtime) > 0 && harassLevel(runtime) < 5);
  }
});

test('hover is not harassment, however often it happens', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 40; index += 1) {
    runtime.observe('cat_hover_reaction', {});
    runtime.advance(200);
  }
  assert.equal(harassLevel(runtime), 0);
  assert.equal(hissRequests(runtime).length, 0);
});

test('sustained dragging crosses the threshold and requests exactly one hiss', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 5; index += 1) {
    harassDrag(runtime);
    runtime.advance(1000);
  }
  assert.equal(hissRequests(runtime).length, 0, 'five quick drags still decay just under the threshold');
  harassDrag(runtime);
  assert.equal(hissRequests(runtime).length, 1);
  assert.equal(runtime.requests.length, 1, 'the hiss owns the action slot instead of a scored action');
  assert.equal(hissRequests(runtime)[0].tier, 'cat1');
  harassDrag(runtime);
  assert.equal(hissRequests(runtime).length, 1, 'a pending hiss is not requested twice');
});

test('three rapid flings or six fast pokes also cross the threshold', () => {
  const flings = createRuntime();
  harassDrag(flings, { rapid: true });
  flings.advance(1500);
  harassDrag(flings, { rapid: true });
  flings.advance(1500);
  assert.equal(hissRequests(flings).length, 0);
  harassDrag(flings, { rapid: true });
  assert.equal(hissRequests(flings).length, 1);

  const pokes = createRuntime();
  for (let index = 0; index < 5; index += 1) {
    harassPoke(pokes);
    pokes.advance(400);
  }
  assert.equal(hissRequests(pokes).length, 0);
  assert.equal(pokes.win.nekoCatMind.isCat1HarassHissDue(), false);
  assert.equal(pokes.providerCalls.length, 0, 'pokes below the threshold do not wake the selector');
  harassPoke(pokes);
  assert.equal(hissRequests(pokes).length, 1);
});

test('harassment decays: a pause lets earlier drags fade below the threshold', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 4; index += 1) {
    harassDrag(runtime);
    runtime.advance(1000);
  }
  const before = harassLevel(runtime);
  runtime.advance(60 * 1000);
  const after = harassLevel(runtime);
  assert.ok(Math.abs(after - before / 8) < 0.01, 'three 20 s half-lives leave one eighth');
  harassDrag(runtime);
  harassDrag(runtime);
  assert.equal(hissRequests(runtime).length, 0);
});

test('hiss start consumes the harassment and the 90 s hard cooldown blocks a repeat', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 6; index += 1) harassDrag(runtime);
  const first = hissRequests(runtime)[0];
  assert.ok(first);
  const fieldsBefore = runtime.win.nekoCatMind.getState().fields;
  startRequest(runtime, first, 'hiss-run-1');
  assert.equal(harassLevel(runtime), 0, 'started consumes the accumulated harassment');
  assert.ok(runtime.win.nekoCatMind.getState().actionCooldowns.cat1_harass_hiss);
  finishHiss(runtime, first, 'hiss-run-1');
  assert.deepEqual(runtime.win.nekoCatMind.getState().fields, fieldsBefore,
    'the hiss result writes no five-field feedback');
  assert.equal(runtime.win.nekoCatMind.getState().activeAction, null);

  runtime.advance(5 * 1000);
  for (let index = 0; index < 8; index += 1) harassDrag(runtime);
  assert.ok(harassLevel(runtime) >= 5);
  assert.equal(runtime.win.nekoCatMind.isCat1HarassHissDue(), false);
  assert.equal(hissRequests(runtime).length, 1, 'no second hiss inside the cooldown');

  runtime.advance(90 * 1000);
  for (let index = 0; index < 6; index += 1) harassDrag(runtime);
  assert.equal(hissRequests(runtime).length, 2, 'renewed harassment after the cooldown hisses again');
});

test('dragging during the hiss ends it through the existing interruption protocol', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 6; index += 1) harassDrag(runtime);
  const request = hissRequests(runtime)[0];
  startRequest(runtime, request, 'hiss-run-drag');
  const fieldsBefore = runtime.win.nekoCatMind.getState().fields;
  finishHiss(runtime, request, 'hiss-run-drag', 'interrupted', 'return-ball-drag-active');
  const state = runtime.win.nekoCatMind.getState();
  assert.equal(state.activeAction, null);
  assert.equal(state.pendingActionRequest, null);
  assert.equal(state.clock.dragInterruptionRecoveryActive, true);
  assert.deepEqual(state.fields, fieldsBefore, 'interruption metadata writes no five-field change');
  const types = runtime.win.nekoCatMind.getRecentEvents().map((event) => event.type);
  assert.ok(types.includes('cat1_harass_hiss_cancelled'));
  assert.ok(types.includes('action_interrupted_by_drag'));
  harassDrag(runtime);
  assert.equal(hissRequests(runtime).length, 1, 'the interrupting drag cannot restart the hiss in cooldown');
});

test('provider rejection keeps the harassment and a later trigger retries', () => {
  const runtime = createRuntime([], '', { hissAllowed: false });
  for (let index = 0; index < 6; index += 1) harassDrag(runtime);
  assert.equal(hissRequests(runtime).length, 0);
  assert.ok(runtime.providerCalls.includes('cat1_harass_hiss'));
  assert.ok(harassLevel(runtime) >= 5, 'a rejected dry-run does not consume the harassment');
  runtime.setHissAllowed(true);
  harassDrag(runtime);
  assert.equal(hissRequests(runtime).length, 1);
});

test('CAT2 and CAT3 drags and pokes never feed the CAT1 hiss', () => {
  for (const tier of ['cat2', 'cat3']) {
    const runtime = createRuntime();
    runtime.setTier(tier);
    for (let index = 0; index < 8; index += 1) {
      harassDrag(runtime, { rapid: true });
      harassPoke(runtime);
    }
    assert.equal(harassLevel(runtime), 0, tier);
    assert.equal(hissRequests(runtime).length, 0, tier);
  }
});

test('a transient gate after the threshold drag retries the hiss alone until it can start', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 5; index += 1) harassDrag(runtime);
  // The real drag release keeps the click suppression up briefly, which is a
  // hard gate for the decision queued by the very drag that crossed the line.
  runtime.setGate('returnPending', true);
  harassDrag(runtime);
  assert.equal(runtime.requests.length, 0);
  assert.ok(runtime.pendingTimerDelays().includes(400), 'a 400 ms hiss retry is armed');
  runtime.advance(400);
  assert.equal(runtime.requests.length, 0, 'still gated: no request, the retry re-arms');
  assert.ok(runtime.pendingTimerDelays().includes(400));
  runtime.setGate('returnPending', false);
  runtime.advance(400);
  assert.equal(hissRequests(runtime).length, 1);
  assert.equal(runtime.requests.length, 1);
});

test('a hiss retry never opens an ordinary action opportunity and stops when the hiss is rejected', () => {
  const runtime = createRuntime([], 'cat1_social_ping', { deferSemanticProvider: true });
  for (let index = 0; index < 5; index += 1) harassDrag(runtime);
  runtime.setGate('returnPending', true);
  harassDrag(runtime);
  assert.equal(runtime.requests.length, 0);
  runtime.setGate('returnPending', false);
  runtime.setSemanticAllowed(true);
  runtime.setHissAllowed(false, 'appearance_unavailable');
  runtime.providerCalls.length = 0;
  runtime.advance(400);
  assert.equal(runtime.requests.length, 0, 'the scored social ping is not started by the retry');
  assert.deepEqual(runtime.providerCalls, ['cat1_harass_hiss']);
  assert.equal(runtime.win.nekoCatMind.getDebugSnapshot().lastDecision.reason, 'harass_hiss_retry_without_hiss');
  assert.equal(runtime.pendingTimerDelays().includes(400), false, 'a provider rejection is not retried');
});

test('the hiss retry stops once the harassment has decayed', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 5; index += 1) harassDrag(runtime);
  runtime.setGate('returnPending', true);
  harassDrag(runtime);
  let retries = 0;
  while (runtime.pendingTimerDelays().includes(400) && retries < 200) {
    runtime.advance(400);
    retries += 1;
  }
  assert.ok(retries > 0 && retries < 200, `retry stopped after ${retries} rounds`);
  assert.ok(harassLevel(runtime) < 5);
  assert.equal(hissRequests(runtime).length, 0);
});

test('a hiss retry that lands on a busy slot steps aside without a decision', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 5; index += 1) harassDrag(runtime);
  runtime.setGate('returnPending', true);
  harassDrag(runtime);
  assert.ok(runtime.pendingTimerDelays().includes(400), 'retry armed behind the gate');
  runtime.setGate('returnPending', false);
  harassDrag(runtime);
  assert.equal(hissRequests(runtime).length, 1, 'the next real trigger already took the slot');
  const lastBefore = runtime.win.nekoCatMind.getDebugSnapshot().lastDecision;
  runtime.advance(400);
  const lastAfter = runtime.win.nekoCatMind.getDebugSnapshot().lastDecision;
  assert.equal(lastAfter.timestamp, lastBefore.timestamp,
    'the stale retry neither records a decision nor could spend a settle turn');
  assert.equal(hissRequests(runtime).length, 1);
});

test('a poke-only decision without the hiss never starts a scored action', () => {
  const runtime = createRuntime([], 'cat1_social_ping', { hissAllowed: false, deferSemanticProvider: true });
  for (let index = 0; index < 5; index += 1) harassPoke(runtime);
  runtime.setSemanticAllowed(true);
  runtime.providerCalls.length = 0;
  harassPoke(runtime);
  assert.ok(harassLevel(runtime) >= 5);
  assert.deepEqual(runtime.providerCalls, ['cat1_harass_hiss']);
  assert.equal(runtime.requests.length, 0, 'the scored social ping is not started by a poke');
  assert.equal(runtime.win.nekoCatMind.getDebugSnapshot().lastDecision.reason, 'harass_hiss_retry_without_hiss');
});

test('retries behind the same hard gate re-arm without flooding decision records', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 5; index += 1) harassDrag(runtime);
  runtime.setGate('returnPending', true);
  harassDrag(runtime);
  const recorded = runtime.win.nekoCatMind.getDebugSnapshot().lastDecision;
  assert.equal(recorded.reason, 'return_pending');
  for (let index = 0; index < 5; index += 1) {
    runtime.advance(400);
    assert.ok(runtime.pendingTimerDelays().includes(400), 'the retry keeps re-arming');
  }
  assert.equal(runtime.win.nekoCatMind.getDebugSnapshot().lastDecision.timestamp, recorded.timestamp,
    'gated retries record no new decision');
  runtime.setGate('returnPending', false);
  runtime.advance(400);
  assert.equal(hissRequests(runtime).length, 1);
});

test('an end-only drag keeps the tier its terminal fact reports', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 8; index += 1) {
    runtime.win.dispatchEvent(new CustomEventLike('neko:cat-mind:observation', {
      detail: {
        type: 'drag_end',
        source: 'test',
        tier: 'cat2',
        timestamp: runtime.now() + 1,
        detail: { activityId: `end-only-cat2-${index}`, pathDistancePx: 220, durationMs: 600 },
      },
    }));
    runtime.advance(2);
  }
  assert.equal(harassLevel(runtime), 0, 'a CAT2 release racing a CAT1 demotion is not CAT1 harassment');
  assert.equal(hissRequests(runtime).length, 0);
});

test('a released drag with no real path is not harassment', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 8; index += 1) {
    harassGestureSeq += 1;
    const activityId = `pinned-drag-${harassGestureSeq}`;
    runtime.observe('drag_start', { activityId });
    runtime.observe('drag_end', { activityId, pathDistancePx: 0, durationMs: 600 });
  }
  assert.equal(harassLevel(runtime), 0);
  assert.equal(runtime.win.nekoCatMind.getState().recentCatInteractionTimes.length, 3,
    'the existing interaction settlement is unchanged');
  assert.equal(hissRequests(runtime).length, 0);
});

test('a poke that lands while the hiss is loading does not linger after the hiss', () => {
  const runtime = createRuntime();
  for (let index = 0; index < 6; index += 1) {
    harassPoke(runtime);
    runtime.advance(400);
  }
  const hiss = hissRequests(runtime)[0];
  assert.ok(hiss, 'the sixth fast poke requests the hiss');
  assert.equal(runtime.win.nekoCatMind.acknowledgeActionRequest({
    requestId: hiss.requestId, actionId: hiss.actionId, status: 'accepted', runId: 'hiss-run', timestamp: runtime.now(),
  }), true);
  // The art is still loading: one more poke lands on the pending slot.
  harassPoke(runtime);
  assert.equal(runtime.win.nekoCatMind.acknowledgeActionRequest({
    requestId: hiss.requestId, actionId: hiss.actionId, status: 'started', runId: 'hiss-run', timestamp: runtime.now(),
  }), true);
  finishHiss(runtime, hiss, 'hiss-run');
  runtime.advance(120 * 1000);
  assert.deepEqual([...runtime.win.nekoCatMind.getDebugSnapshot().scheduler.deferredTriggers], [],
    'the leftover poke is dropped once the hiss has run');

  const before = runtime.win.nekoCatMind.getDebugSnapshot().lastDecision;
  runtime.providerCalls.length = 0;
  runtime.observe('cat1_walk_done_near_chat', { reason: 'walk-done' });
  const after = runtime.win.nekoCatMind.getDebugSnapshot().lastDecision;
  assert.equal(after.timestamp, before.timestamp, 'walk-done opens no ordinary decision');
  assert.deepEqual(runtime.providerCalls, []);
  assert.equal(hissRequests(runtime).length, 1);
});
