const { expandInitDomains } = require('../support/shell-template.cjs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const adapterPath = path.join(
  projectRoot,
  'static',
  'app',
  'app-desktop-window-sensing.js',
);
const templatePath = path.join(projectRoot, 'templates', 'index.html');

class EventTargetLike {
  constructor() {
    this.listeners = new Map();
  }

  addEventListener(type, listener) {
    const bucket = this.listeners.get(type) || [];
    bucket.push(listener);
    this.listeners.set(type, bucket);
  }

  removeEventListener(type, listener) {
    const bucket = this.listeners.get(type) || [];
    this.listeners.set(type, bucket.filter(candidate => candidate !== listener));
  }

  dispatchEvent(event) {
    const bucket = this.listeners.get(event.type) || [];
    bucket.slice().forEach(listener => listener.call(this, event));
    return true;
  }
}

class CustomEventLike {
  constructor(type, init = {}) {
    this.type = type;
    this.detail = init.detail || {};
  }
}

function createDeferred() {
  let resolve;
  const promise = new Promise(resolvePromise => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}

async function flushPromises() {
  await Promise.resolve();
  await Promise.resolve();
  await new Promise(resolve => setImmediate(resolve));
}

function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

function createRuntime(options = {}) {
  const window = new EventTargetLike();
  const observations = [];
  const starts = [];
  const stops = [];
  const subscriptions = [];
  let changedListener = null;
  let unsubscribeCount = 0;
  let now = 1000;
  let currentTier = 'cat1';

  window.NekoCatMindContract = {
    EVENT_NAMES: {
      OBSERVATION: 'neko:cat-mind:observation',
      CAT_LOCAL_ACTIVE_CHANGE: 'neko:cat-local-active-change',
    },
    OBSERVATION_TYPES: {
      DESKTOP_OCCLUSION_OR_LAYER_CHANGE: 'desktop_occlusion_or_layer_change',
    },
  };
  window.nekoCatMind = {
    getState: () => ({ active: true, tier: currentTier }),
  };

  if (options.bridge !== false) {
    window.nekoDesktopWindowSensing = {
      start(startOptions = {}) {
        starts.push({
          at: now,
          mode: startOptions.mode === 'gravity' ? 'gravity' : 'legacy',
        });
        if (typeof options.start === 'function') {
          return options.start(startOptions, starts.length);
        }
        return Promise.resolve({
          status: 'ready',
          sessionId: `session-${starts.length}`,
          rect: { x: 10, y: 20, width: 300, height: 200 },
        });
      },
      stop(sessionId) {
        stops.push(sessionId);
        return Promise.resolve({ status: 'stopped' });
      },
      onChanged(listener) {
        changedListener = listener;
        subscriptions.push(listener);
        let active = true;
        return () => {
          if (!active) return;
          active = false;
          unsubscribeCount += 1;
          if (changedListener === listener) changedListener = null;
        };
      },
    };
  }

  window.addEventListener('neko:cat-mind:observation', event => {
    observations.push(event.detail);
  });

  const source = flatDomainScript(adapterPath);
  const context = vm.createContext({
    window,
    CustomEvent: CustomEventLike,
    Date: { now: () => now },
    Promise,
    Object,
    Array,
    Number,
    Set,
    console,
  });
  vm.runInContext(source, context, {
    filename: 'static/app/app-desktop-window-sensing.js',
  });

  return {
    window,
    observations,
    starts,
    stops,
    subscriptions,
    get unsubscribeCount() {
      return unsubscribeCount;
    },
    setNow(value) {
      now = value;
    },
    setTier(value) {
      currentTier = value;
    },
    publishCatState(detail) {
      window.dispatchEvent(new CustomEventLike(
        'neko:cat-local-active-change',
        { detail },
      ));
    },
    publishTierState(detail) {
      if (detail && ['cat1', 'cat2', 'cat3'].includes(detail.tier)) {
        currentTier = detail.tier;
      }
      window.dispatchEvent(new CustomEventLike(
        'neko:auto-goodbye:state-change',
        { detail },
      ));
    },
    publishPlaygroundState(detail) {
      window.dispatchEvent(new CustomEventLike(
        'neko:idle-cat1-playground-state',
        { detail },
      ));
    },
    publishGoodbyeStateCleared(detail = {}) {
      window.dispatchEvent(new CustomEventLike(
        'neko:goodbye-state-cleared',
        { detail },
      ));
    },
    publishChanged(detail) {
      if (changedListener) changedListener(detail);
    },
  };
}

test('adapter is loaded after Cat Mind and before goodbye can enter CAT1', () => {
  const template = expandInitDomains(fs.readFileSync(templatePath, 'utf8'));
  const catMind = 'data-init-domain="app-cat-mind"';
  const adapter = 'data-init-domain="app-desktop-window-sensing"';
  const autoGoodbye = 'data-init-domain="app-auto-goodbye"';

  assert.ok(template.includes(catMind));
  assert.ok(template.includes(adapter));
  assert.ok(template.includes(autoGoodbye));
  assert.ok(template.indexOf(catMind) < template.indexOf(adapter));
  assert.ok(template.indexOf(adapter) < template.indexOf(autoGoodbye));
});

test('adapter stays idle before a real cat appearance and ignores ball appearance', async () => {
  const runtime = createRuntime();

  runtime.publishCatState({ active: false, appearance: 'cat' });
  runtime.publishCatState({ active: true, appearance: 'ball' });
  await flushPromises();

  assert.equal(runtime.starts.length, 0);
  assert.equal(runtime.subscriptions.length, 0);
  assert.equal(runtime.observations.length, 0);
});

test('one CAT1 phase owns one formal sensing session and forwards safe observations', async () => {
  const runtime = createRuntime();

  runtime.publishCatState({
    active: true,
    appearance: 'cat',
    tier: 'cat1',
    source: 'manual-goodbye',
  });
  await flushPromises();

  assert.equal(runtime.starts.length, 1);
  assert.equal(runtime.subscriptions.length, 1);
  assert.deepEqual(plain(runtime.observations[0]), {
    type: 'desktop_occlusion_or_layer_change',
    source: 'desktop-window-sensing',
    tier: 'cat1',
    timestamp: 1000,
    detail: {
      status: 'current',
      changes: [],
      movement: null,
      rect: { x: 10, y: 20, width: 300, height: 200 },
    },
  });

  runtime.publishCatState({
    active: true,
    appearance: 'cat',
    tier: 'cat1',
    source: 'duplicate-cat-active',
  });
  await flushPromises();
  assert.equal(runtime.starts.length, 1);

  runtime.setNow(2000);
  runtime.publishChanged({
    status: 'changed',
    sessionId: 'session-1',
    changes: ['identity', 'position'],
    movement: { x: 1, y: -1 },
    rect: { x: 40, y: 50, width: 320, height: 220 },
    title: 'must-not-cross',
    pid: 123,
    id: 456,
  });

  assert.deepEqual(plain(runtime.observations[1]), {
    type: 'desktop_occlusion_or_layer_change',
    source: 'desktop-window-sensing',
    tier: 'cat1',
    timestamp: 2000,
    detail: {
      status: 'changed',
      changes: ['identity', 'position'],
      movement: { x: 1, y: -1 },
      rect: { x: 40, y: 50, width: 320, height: 220 },
    },
  });
  assert.equal(JSON.stringify(runtime.observations).includes('must-not-cross'), false);
  assert.equal(JSON.stringify(runtime.observations).includes('session-1'), false);

  runtime.publishTierState({
    type: 'visual-tier',
    tier: 'cat2',
    source: 'auto-goodbye',
  });
  await flushPromises();

  assert.deepEqual(runtime.stops, ['session-1']);
  assert.equal(runtime.unsubscribeCount, 1);

  runtime.publishChanged({
    status: 'changed',
    sessionId: 'session-1',
    changes: ['size'],
    movement: null,
    rect: { x: 40, y: 50, width: 400, height: 220 },
  });
  assert.equal(runtime.observations.length, 2);

  runtime.publishTierState({
    type: 'visual-tier',
    tier: 'cat1',
    source: 'return-ball-drag-demotion',
  });
  await flushPromises();

  assert.equal(runtime.starts.length, 2);
  assert.equal(runtime.observations.length, 3);
  assert.equal(runtime.observations[2].tier, 'cat1');

  runtime.publishCatState({
    active: false,
    appearance: 'cat',
    reason: 'return-commit',
  });
  await flushPromises();

  assert.deepEqual(runtime.stops, ['session-1', 'session-2']);
  assert.equal(runtime.unsubscribeCount, 2);
});

test('leaving cat appearance stops a start result that arrives late', async () => {
  const deferred = createDeferred();
  const runtime = createRuntime({ start: () => deferred.promise });

  runtime.publishCatState({
    active: true,
    appearance: 'cat',
    tier: 'cat1',
  });
  runtime.publishCatState({ active: false, appearance: 'cat' });

  deferred.resolve({
    status: 'ready',
    sessionId: 'late-session',
    rect: { x: 10, y: 20, width: 300, height: 200 },
  });
  await flushPromises();

  assert.deepEqual(runtime.stops, ['late-session']);
  assert.equal(runtime.observations.length, 0);
  assert.equal(runtime.unsubscribeCount, 1);
});

test('a late start result never breaks the next CAT1 session subscription', async () => {
  const deferred = createDeferred();
  let startCount = 0;
  const runtime = createRuntime({
    start: () => {
      startCount += 1;
      if (startCount === 1) return deferred.promise;
      return Promise.resolve({
        status: 'ready',
        sessionId: 'session-2',
        rect: { x: 10, y: 20, width: 300, height: 200 },
      });
    },
  });

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  runtime.publishCatState({ active: false, appearance: 'cat' });
  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();

  deferred.resolve({
    status: 'ready',
    sessionId: 'stale-session',
    rect: { x: 10, y: 20, width: 300, height: 200 },
  });
  await flushPromises();

  const before = runtime.observations.length;
  runtime.publishChanged({
    status: 'changed',
    sessionId: 'session-2',
    changes: ['size'],
    movement: null,
    rect: { x: 40, y: 50, width: 400, height: 220 },
  });

  assert.equal(runtime.observations.length, before + 1);
  assert.deepEqual(runtime.stops, ['stale-session']);
});

test('switching to Playground invalidates a pending legacy start before it resolves', async () => {
  const pending = new Map();
  const runtime = createRuntime({
    start: ({ mode }, count) => {
      const deferred = createDeferred();
      pending.set(count, deferred);
      return deferred.promise;
    },
  });

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  runtime.publishPlaygroundState({ active: true, tier: 'cat1' });
  await flushPromises();

  assert.deepEqual(runtime.starts.map(start => start.mode), ['legacy', 'gravity']);
  assert.deepEqual(runtime.stops, []);

  pending.get(2).resolve({
    status: 'ready', sessionId: 'gravity-session',
    rect: { x: 10, y: 20, width: 300, height: 200 }, windows: [],
  });
  await flushPromises();
  pending.get(1).resolve({
    status: 'ready', sessionId: 'stale-legacy-session',
    rect: { x: 10, y: 20, width: 300, height: 200 },
  });
  await flushPromises();

  assert.deepEqual(runtime.stops, ['stale-legacy-session']);
  assert.equal(runtime.window.nekoDesktopWindowSensingContext.getCurrent().sessionId, 'gravity-session');
  assert.equal(runtime.window.nekoDesktopWindowSensingContext.getCurrent().windows.length, 0);
});

test('leaving Playground invalidates a pending gravity start before legacy resumes', async () => {
  const pending = new Map();
  const runtime = createRuntime({
    start: ({ mode }, count) => {
      const deferred = createDeferred();
      pending.set(count, deferred);
      return deferred.promise;
    },
  });

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  pending.get(1).resolve({
    status: 'ready', sessionId: 'legacy-session',
    rect: { x: 10, y: 20, width: 300, height: 200 },
  });
  await flushPromises();

  runtime.publishPlaygroundState({ active: true, tier: 'cat1' });
  await flushPromises();
  runtime.publishPlaygroundState({ active: false, tier: 'cat1' });
  await flushPromises();

  assert.deepEqual(runtime.starts.map(start => start.mode), ['legacy', 'gravity', 'legacy']);
  pending.get(3).resolve({
    status: 'ready', sessionId: 'resumed-legacy-session',
    rect: { x: 10, y: 20, width: 300, height: 200 },
  });
  await flushPromises();
  pending.get(2).resolve({
    status: 'ready', sessionId: 'stale-gravity-session',
    rect: { x: 10, y: 20, width: 300, height: 200 }, windows: [],
  });
  await flushPromises();

  assert.deepEqual(runtime.stops, ['legacy-session', 'stale-gravity-session']);
  assert.equal(runtime.window.nekoDesktopWindowSensingContext.getCurrent().sessionId, 'resumed-legacy-session');
  assert.equal(runtime.window.nekoDesktopWindowSensingContext.getCurrent().windows, undefined);
});

test('character switch clears the active sensing session and allows a fresh CAT1 session', async () => {
  const runtime = createRuntime();

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  runtime.publishGoodbyeStateCleared({ reason: 'character-switch' });
  await flushPromises();

  assert.deepEqual(runtime.stops, ['session-1']);
  assert.equal(runtime.unsubscribeCount, 1);

  const before = runtime.observations.length;
  runtime.publishChanged({
    status: 'changed',
    sessionId: 'session-1',
    changes: ['identity'],
    movement: null,
    rect: { x: 40, y: 50, width: 300, height: 200 },
  });
  assert.equal(runtime.observations.length, before);

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  assert.equal(runtime.starts.length, 2);
});

test('switching to ball or unloading the page stops the current cat session', async () => {
  const runtime = createRuntime();

  runtime.publishCatState({
    active: true,
    appearance: 'cat',
    tier: 'cat1',
  });
  await flushPromises();
  runtime.publishCatState({
    active: false,
    appearance: 'ball',
    reason: 'appearance-change',
  });
  await flushPromises();
  assert.deepEqual(runtime.stops, ['session-1']);

  runtime.publishCatState({
    active: true,
    appearance: 'cat',
    tier: 'cat1',
  });
  await flushPromises();
  runtime.window.dispatchEvent({ type: 'pagehide' });
  await flushPromises();

  assert.deepEqual(runtime.stops, ['session-1', 'session-2']);
  assert.equal(runtime.unsubscribeCount, 2);
});

test('gravity keeps one scene session across all three tiers and stops on final exit', async () => {
  const runtime = createRuntime();
  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  runtime.publishPlaygroundState({ active: true, tier: 'cat1' });
  await flushPromises();
  const stops = runtime.stops.length;
  const observations = runtime.observations.length;
  for (const tier of ['cat2', 'cat3', 'cat1', 'cat3']) {
    runtime.publishTierState({ type: 'visual-tier', tier });
    runtime.publishCatState({ active: true, appearance: 'cat', tier });
    await flushPromises();
    assert.equal(runtime.starts.length, 2);
    assert.equal(runtime.stops.length, stops);
    assert.equal(runtime.observations.length, observations);
  }
  runtime.publishPlaygroundState({ active: false, tier: 'cat3' });
  await flushPromises();
  assert.equal(runtime.stops.length, stops + 1);
  assert.equal(runtime.window.nekoDesktopWindowSensingContext.getCurrent(), null);
});

test('ordinary CAT2 and CAT3 do not start window sensing', async () => {
  const runtime = createRuntime();

  runtime.setTier('cat2');
  runtime.publishCatState({
    active: true,
    appearance: 'cat',
    tier: 'cat2',
  });
  runtime.publishTierState({
    type: 'visual-tier',
    tier: 'cat3',
    source: 'auto-goodbye',
  });
  await flushPromises();

  assert.equal(runtime.starts.length, 0);
  assert.equal(runtime.subscriptions.length, 0);
  assert.equal(runtime.observations.length, 0);
  assert.equal(runtime.window.nekoDesktopWindowSensingContext.getCurrent(), null);

  runtime.publishTierState({
    type: 'visual-tier',
    tier: 'cat1',
    source: 'return-ball-drag-demotion',
  });
  await flushPromises();

  assert.equal(runtime.starts.length, 1);
  assert.equal(runtime.observations[0].tier, 'cat1');
});

test('ordinary web pages without the desktop bridge remain unaffected', async () => {
  const runtime = createRuntime({ bridge: false });

  assert.equal(runtime.window.nekoDesktopWindowSensingContext, undefined);
  runtime.publishCatState({
    active: true,
    appearance: 'cat',
    tier: 'cat1',
  });
  runtime.publishCatState({
    active: false,
    appearance: 'cat',
    reason: 'return-commit',
  });
  await flushPromises();

  assert.equal(runtime.starts.length, 0);
  assert.equal(runtime.observations.length, 0);
});

test('one desktop session owner shares the latest safe result with parallel consumers', async () => {
  const runtime = createRuntime();
  const shared = runtime.window.nekoDesktopWindowSensingContext;
  const received = [];

  assert.ok(shared);
  assert.equal(Object.isFrozen(shared), true);
  assert.deepEqual(Object.keys(shared), ['getCurrent', 'subscribe']);
  assert.equal(shared.getCurrent(), null);
  const unsubscribe = shared.subscribe((value) => received.push(plain(value)));

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();

  assert.deepEqual(plain(shared.getCurrent()), {
    status: 'current',
    sessionId: 'session-1',
    revision: 1,
    changes: [],
    movement: null,
    rect: { x: 10, y: 20, width: 300, height: 200 },
    timestamp: 1000,
  });
  assert.equal(runtime.starts.length, 1);
  assert.equal(runtime.subscriptions.length, 1);

  runtime.setNow(2000);
  runtime.publishChanged({
    status: 'changed',
    sessionId: 'session-1',
    changes: ['position'],
    movement: { x: 1, y: 0 },
    rect: { x: 30, y: 20, width: 300, height: 200 },
    title: 'must-not-cross',
  });

  assert.deepEqual(plain(shared.getCurrent()), {
    status: 'changed',
    sessionId: 'session-1',
    revision: 2,
    changes: ['position'],
    movement: { x: 1, y: 0 },
    rect: { x: 30, y: 20, width: 300, height: 200 },
    timestamp: 2000,
  });
  assert.equal(JSON.stringify(received).includes('must-not-cross'), false);
  assert.equal(runtime.observations.length, 2);

  unsubscribe();
  unsubscribe();
  assert.equal(runtime.stops.length, 0);
});

test('stable current facts reach desktop interactions without flooding Cat Mind observations', async () => {
  const runtime = createRuntime();
  const shared = runtime.window.nekoDesktopWindowSensingContext;
  const received = [];
  shared.subscribe((value) => received.push(value === null ? null : plain(value)));

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  assert.equal(runtime.observations.length, 1);
  assert.equal(received.length, 1);

  runtime.setNow(1200);
  runtime.publishChanged({
    status: 'current',
    sessionId: 'session-1',
    changes: [],
    movement: null,
    rect: { x: 10, y: 20, width: 300, height: 200 },
  });

  assert.equal(received.length, 2);
  assert.equal(received[1].revision, 2);
  assert.equal(received[1].status, 'current');
  assert.equal(runtime.observations.length, 1);
});

test('shared consumer failures are isolated and session stop clears the current result', async () => {
  const runtime = createRuntime();
  const shared = runtime.window.nekoDesktopWindowSensingContext;
  const received = [];
  shared.subscribe(() => { throw new Error('consumer failed'); });
  shared.subscribe((value) => received.push(value === null ? null : plain(value)));

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  const oldListener = runtime.subscriptions[0];

  assert.equal(received.length, 1);
  assert.equal(runtime.observations.length, 1);

  runtime.publishCatState({ active: false, appearance: 'cat' });
  await flushPromises();

  assert.equal(shared.getCurrent(), null);
  assert.equal(received.at(-1), null);
  assert.deepEqual(runtime.stops, ['session-1']);

  oldListener({
    status: 'changed',
    sessionId: 'session-1',
    changes: ['size'],
    movement: null,
    rect: { x: 10, y: 20, width: 400, height: 200 },
  });
  assert.equal(shared.getCurrent(), null);

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  const freshResult = plain(shared.getCurrent());
  const observationCount = runtime.observations.length;
  oldListener({
    status: 'changed',
    sessionId: 'session-1',
    changes: ['identity'],
    movement: null,
    rect: { x: 999, y: 999, width: 100, height: 100 },
  });
  assert.deepEqual(plain(shared.getCurrent()), freshResult);
  assert.equal(runtime.observations.length, observationCount);
});

test('shared unavailable results contain no stale rect and dispose removes the desktop context', async () => {
  const runtime = createRuntime();
  const shared = runtime.window.nekoDesktopWindowSensingContext;

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  runtime.publishChanged({
    status: 'unavailable',
    sessionId: 'session-1',
    reason: 'no-window',
    rect: { x: 10, y: 20, width: 300, height: 200 },
  });

  assert.deepEqual(plain(shared.getCurrent()), {
    status: 'unavailable',
    sessionId: 'session-1',
    revision: 2,
    reason: 'no-window',
    timestamp: 1000,
  });

  runtime.window.dispatchEvent({ type: 'pagehide' });
  await flushPromises();
  assert.equal('nekoDesktopWindowSensingContext' in runtime.window, false);
});

test('busy gravity starts stay pending instead of becoming a false empty scene', async () => {
  const runtime = createRuntime({
    start: ({ mode }) => Promise.resolve({
      status: mode === 'gravity' ? 'pending' : 'ready',
      sessionId: 'gravity-session',
      reason: mode === 'gravity' ? 'busy' : undefined,
      rect: mode === 'gravity' ? undefined : { x: 10, y: 20, width: 300, height: 200 },
    }),
  });
  const shared = runtime.window.nekoDesktopWindowSensingContext;
  const received = [];
  shared.subscribe(value => received.push(value === null ? null : plain(value)));

  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  runtime.publishPlaygroundState({ active: true, tier: 'cat1' });
  await flushPromises();

  assert.deepEqual(plain(shared.getCurrent()), {
    status: 'pending', sessionId: 'gravity-session', revision: 2,
    reason: 'busy', timestamp: 1000,
  });
  assert.equal(runtime.observations.length, 1,
    'busy is an internal sensing state, not a Cat Mind observation');
  assert.equal(received.at(-1).status, 'pending');
});

test('adapter has no reader, polling timer, DOM state or Cat Mind action producer', () => {
  const source = flatDomainScript(adapterPath);

  assert.doesNotMatch(source, /\b(?:activeWindow|openWindows|get-windows)\b/);
  assert.doesNotMatch(source, /\b(?:setInterval|setTimeout)\s*\(/);
  assert.doesNotMatch(source, /\b(?:document|querySelector|getElementById)\b/);
  assert.doesNotMatch(source, /cat-mind:action-request/);
  assert.doesNotMatch(source, /nekoDesktopWindowSensing\.start\(\)/);
});

test('shared scenes preserve only opaque keys and geometry, including background-only updates', async () => {
  const runtime = createRuntime();
  runtime.publishCatState({ active: true, appearance: 'cat', tier: 'cat1' });
  await flushPromises();
  const rect = { x: 10, y: 20, width: 300, height: 200 };
  const observationCount = runtime.observations.length;
  runtime.publishChanged({ status: 'current', sessionId: 'session-1', rect, changes: [], movement: null,
    windows: [{ key: 'window-1', kind: 'external', rect, pid: 34, title: 'private-title', collisionOnly: true },
      { key: 'window-2', kind: 'app', rect: { ...rect, x: 400 }, collisionOnly: true }] });
  const shared = runtime.window.nekoDesktopWindowSensingContext.getCurrent();
  assert.equal(shared.windows.length, 2);
  assert.equal(shared.windows[1].rect.x, 400);
  assert.equal(shared.windows[1].collisionOnly, true);
  assert.notEqual(shared.windows[0].collisionOnly, true);
  assert.equal(Object.isFrozen(shared.windows[0].rect), true);
  assert.equal(JSON.stringify(shared).includes('private-title'), false);
  assert.equal(runtime.observations.length, observationCount, 'scene-only geometry does not flood Cat Mind');
  runtime.publishChanged({ status: 'current', sessionId: 'session-1', rect, changes: [], movement: null,
    windows: [{ key: 'window-2', kind: 'app', rect: { ...rect, x: 400 }, collisionOnly: false }] });
  assert.notEqual(runtime.window.nekoDesktopWindowSensingContext.getCurrent().windows[0].collisionOnly, true);
  for (const windows of [undefined, null, {}, false, 'invalid']) {
    runtime.publishChanged({ status: 'current', sessionId: 'session-1', rect, changes: [], movement: null, windows });
    const current = runtime.window.nekoDesktopWindowSensingContext.getCurrent();
    assert.equal(Object.hasOwn(current, 'windows'), false, 'malformed scenes preserve the legacy rect fallback');
    assert.deepEqual(plain(current.rect), rect);
  }
  runtime.publishChanged({ status: 'current', sessionId: 'session-1', rect, changes: [], movement: null, windows: [] });
  assert.deepEqual(plain(runtime.window.nekoDesktopWindowSensingContext.getCurrent().windows), [],
    'an explicit empty scene must not resurrect the legacy container');
});
