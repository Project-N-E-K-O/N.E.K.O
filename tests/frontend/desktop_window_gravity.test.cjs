const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const avatar = path.join(root, 'static/avatar/avatar-ui-buttons');
const { runMigratedPartInContext } = require(path.join(root, 'static/app-part-test-utils.cjs'));

class Classes {
  constructor() { this.values = new Set(); }
  add(...names) { names.forEach(name => this.values.add(name)); }
  remove(...names) { names.forEach(name => this.values.delete(name)); }
  contains(name) { return this.values.has(name); }
  toggle(name, force) {
    const active = force === undefined ? !this.contains(name) : !!force;
    if (active) this.add(name); else this.remove(name);
    return active;
  }
}

function style(values = {}) {
  return Object.assign({
    setProperty(name, value) { this[name] = String(value); },
    removeProperty(name) { delete this[name]; },
    getPropertyValue(name) { return this[name] || ''; },
  }, values);
}

function installYarnActivation(r) {
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  Object.assign(r.context, {
    setTimeout: r.window.setTimeout, clearTimeout: r.window.clearTimeout,
    _forEachNekoIdleReturnButton: callback => callback(r.button),
    _clearNekoIdleCat1PlaygroundPointerListeners() {},
    _installNekoIdleCat1PlaygroundPointerListeners() {},
    _startNekoIdleCat1PlaygroundPhysics() {},
    _dispatchNekoIdleCat1PlaygroundYarnActivate() { throw new Error('cancellation must not activate yarn'); },
  });
  for (const name of ['_getNekoIdleCat1PlaygroundScreenPoint', '_recordNekoIdleCat1PlaygroundPointerSample',
    '_getNekoIdleCat1PlaygroundPointerVelocity', '_getNekoIdleCat1PlaygroundThrowAngularVelocity',
    '_handleNekoIdleCat1PlaygroundPointerDownForBody', '_handleNekoIdleCat1PlaygroundPointerUp',
    '_suppressNekoIdleCat1PlaygroundClick', '_getNekoIdleCat1PlaygroundPointerEventTime',
    '_finishNekoIdleCat1PlaygroundBubblePointer',
    '_dispatchNekoIdleCat1PlaygroundDragState', '_disposeNekoIdleCat1PlaygroundBody',
    '_removeNekoIdleCat1PlaygroundYarnBody',
    '_releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold',
    '_handleNekoIdleCat1PlaygroundYarnActivationAck']) {
    const start = source.indexOf(`function ${name}(`);
    assert.notEqual(start, -1, name);
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
  }
}

for (const bodyId of ['yarn', 'desktop-yarn']) {
  for (const dragging of [false, true]) {
    test(`confirmed activation cancels ${bodyId} ${dragging ? 'drag' : 'press'} before removal`, () => {
      const r = runtime();
      installYarnActivation(r);
      const captures = [], removed = [], dragEvents = [];
      const body = {
        id: bodyId, desktop: bodyId === 'desktop-yarn', x: 300, y: 200,
        yarnGeneration: 1,
        element: {
          setPointerCapture: id => captures.push(['set', id]),
          releasePointerCapture: id => captures.push(['release', id]),
          parentNode: { removeChild: element => removed.push(element) },
        },
      };
      const cat = { id: 'cat', vx: 123, vy: -45 };
      const state = r.button.__nekoIdleCat1PlaygroundDropState = {
        active: true, released: false, container: r.container, phase: 'ballistic',
        thoughtBubblePointerIds: new Set(),
        bodies: new Map([['cat', cat], [bodyId, body]]), pointerBodyId: '',
        restoreChatOnExit: true,
        pendingYarnActivationId: 'request-1', pendingYarnActivationGeneration: 1,
        pendingYarnActivationTimer: r.window.setTimeout(() => {}),
      };
      const phase = state.phase;
      r.window.addEventListener('neko:idle-cat1-playground-drag-state', event => dragEvents.push(event.detail));
      r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, body, {
        pointerId: 17, clientX: 300, clientY: 200, stopPropagation() {},
      });
      if (dragging) {
        state.draggingBodyId = bodyId;
        state.pointerMoved = true;
        state.phase = 'dragging';
        r.container.setAttribute('data-neko-cat1-playground-dragging', bodyId);
      }
      assert.equal(r.context._handleNekoIdleCat1PlaygroundYarnActivationAck({
        detail: { activationId: 'request-1', confirmed: true },
      }), true);
      assert.equal(state.bodies.has(bodyId), false);
      assert.equal(state.bodies.get('cat'), cat);
      assert.equal(cat.vx, 123); assert.equal(cat.vy, -45);
      assert.equal(state.pointerBodyId, '');
      assert.equal(state.pointerId, null);
      assert.equal(state.draggingBodyId || '', '');
      assert.equal(state.pointerSampleSession, null);
      assert.equal(body.dragging, false);
      assert.equal(r.container.getAttribute('data-neko-cat1-playground-dragging'), null);
      assert.equal(state.phase, phase);
      assert.deepEqual(captures, [['set', 17], ['release', 17]]);
      assert.equal(removed.length, body.desktop ? 1 : 0);
      const expectedDragEvents = body.desktop ? 2 : (dragging ? 1 : 0);
      assert.equal(dragEvents.length, expectedDragEvents);
      if (dragging) {
        const end = dragEvents[dragEvents.length - 1];
        assert.equal(end.active, false);
        assert.equal(end.bodyId, bodyId);
      }
      assert.equal(r.button.getAttribute('data-neko-idle-tier'), 'cat1');
      assert.equal(state.pendingYarnActivationTimer, 0);
      assert.equal(state.restoreChatOnExit, false,
        'a confirmed restore consumes the entry-created minimization ownership');
      assert.equal(r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, { pointerId: 17 }), false);
      assert.equal(dragEvents.length, expectedDragEvents, 'later pointerup must not duplicate drag end');
    });
  }
}

test('a question block press holds pet input until the pointer is released', () => {
  const r = runtime();
  installYarnActivation(r);
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  const helper = '_releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold';
  const helperStart = source.indexOf(`function ${helper}(`);
  vm.runInContext(source.slice(helperStart, source.indexOf('\n}', helperStart) + 2), r.context);
  const body = {
    id: 'question-block', x: 10, y: 20, dragging: false,
    element: { setPointerCapture() {}, releasePointerCapture() {} },
  };
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, container: r.container, phase: 'dropping',
    thoughtBubblePointerIds: new Set(),
    bodies: new Map([['question-block', body]]), pointerBodyId: '',
  };
  const dragEvents = [];
  r.window.addEventListener('neko:idle-cat1-playground-drag-state', event => dragEvents.push(event.detail));
  const press = { pointerId: 1, clientX: 40, clientY: 50, stopPropagation() {} };

  r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, body, press);
  assert.equal(r.container.getAttribute('data-neko-cat1-playground-pointer'), 'question-block');
  assert.equal(state.draggingBodyId || '', '');
  assert.equal(dragEvents[0].active, true);
  assert.equal(dragEvents[0].bodyId, 'question-block');
  r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, { pointerId: 1, type: 'pointerup' });
  assert.equal(r.container.getAttribute('data-neko-cat1-playground-pointer'), null);
  assert.equal(dragEvents.length, 2);
  assert.equal(dragEvents[1].active, false);

  r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, body, press);
  state.draggingBodyId = 'question-block';
  state.pointerMoved = true;
  state.phase = 'dragging';
  r.container.setAttribute('data-neko-cat1-playground-dragging', 'question-block');
  r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, { pointerId: 1, type: 'pointerup' });
  assert.equal(r.container.getAttribute('data-neko-cat1-playground-pointer'), null);
  assert.equal(r.container.getAttribute('data-neko-cat1-playground-dragging'), null);
  assert.equal(dragEvents.length, 4);
  assert.equal(dragEvents[3].active, false);
  assert.equal(dragEvents[3].bodyId, 'question-block');
});

test('activation rejection preserves yarn drag, and confirmation preserves a different body drag', () => {
  const r = runtime();
  installYarnActivation(r);
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, container: r.container, phase: 'dragging',
    thoughtBubblePointerIds: new Set(),
    bodies: new Map([['cat', { id: 'cat', dragging: true }], ['yarn', { id: 'yarn', yarnGeneration: 1 }]]),
    pointerBodyId: 'yarn', pointerId: 17, draggingBodyId: 'yarn', pendingYarnActivationId: 'request-1',
    pendingYarnActivationGeneration: 1,
  };
  r.container.setAttribute('data-neko-cat1-playground-dragging', 'yarn');
  r.context._handleNekoIdleCat1PlaygroundYarnActivationAck({ detail: { activationId: 'request-1', confirmed: false } });
  assert.equal(state.bodies.has('yarn'), true);
  assert.equal(state.pointerBodyId, 'yarn');
  assert.equal(state.draggingBodyId, 'yarn');
  assert.equal(r.container.getAttribute('data-neko-cat1-playground-dragging'), 'yarn');
  state.pointerBodyId = state.draggingBodyId = 'cat';
  state.pendingYarnActivationId = 'request-2';
  state.pendingYarnActivationGeneration = 1;
  r.container.setAttribute('data-neko-cat1-playground-dragging', 'cat');
  r.context._handleNekoIdleCat1PlaygroundYarnActivationAck({ detail: { activationId: 'request-2', confirmed: true } });
  assert.equal(state.bodies.has('yarn'), false);
  assert.equal(state.pointerBodyId, 'cat');
  assert.equal(state.draggingBodyId, 'cat');
  assert.equal(state.pointerId, 17);
  assert.equal(state.bodies.get('cat').dragging, true);
  assert.equal(r.container.getAttribute('data-neko-cat1-playground-dragging'), 'cat');
});

test('one Playground session recreates yarn across cycles and ignores a late prior ACK', () => {
  const r = runtime();
  installPlaygroundSetting(r);
  const cat = { id: 'cat' };
  const question = { id: 'question-block' };
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, yarnEnabled: true, yarnGeneration: 0,
    bodies: new Map([['cat', cat], ['question-block', question]]),
    targetMode: 'none', targetElement: null, targetScreenRect: null,
    pointerHandlers: [], pointerBodyId: '', pointerId: null,
    pendingYarnActivationId: '', pendingYarnActivationGeneration: 0,
    pendingYarnActivationTimer: 0,
  };
  let visualCleanups = 0;
  r.context._prepareNekoIdleCat1PlaygroundDomYarnVisual = () => ({
    rotationElement: {}, cleanup() { visualCleanups++; },
  });
  r.context._createNekoIdleCat1PlaygroundPhysicsBody = (id, element) => ({ id, element });
  r.context._activateNekoIdleCat1PlaygroundBodyCollisionDeformation = () => true;
  r.context._clearNekoIdleCat1PlaygroundPointerListeners = () => {};
  r.context._installNekoIdleCat1PlaygroundPointerListeners = () => {};
  r.context._startNekoIdleCat1PlaygroundPhysics = () => {};
  Object.assign(r.context, {
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS: 1,
    _readNekoIdleCat1PlaygroundYarnMass: () => 1,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ: 0.9,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS: {},
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS: {},
  });
  const target = { mode: 'dom', shell: {}, rect: { left: 10, top: 20, width: 50, height: 50 } };

  assert.equal(r.context._attachNekoIdleCat1PlaygroundYarnBody(r.button, target), true);
  assert.equal(state.bodies.get('yarn').yarnGeneration, 1);
  state.pendingYarnActivationId = 'cycle-1';
  state.pendingYarnActivationGeneration = 1;
  r.context._removeNekoIdleCat1PlaygroundYarnBody(r.button);
  assert.equal(r.context._attachNekoIdleCat1PlaygroundYarnBody(r.button, target), true);
  assert.equal(state.bodies.get('yarn').yarnGeneration, 2);

  r.context._handleNekoIdleCat1PlaygroundYarnActivationAck({
    detail: { activationId: 'cycle-1', confirmed: true },
  });
  assert.equal(state.bodies.get('yarn').yarnGeneration, 2, 'late ACK cannot consume the next cycle');
  assert.equal(state.bodies.get('cat'), cat);
  assert.equal(state.bodies.get('question-block'), question);

  state.pendingYarnActivationId = 'cycle-2';
  state.pendingYarnActivationGeneration = 2;
  r.context._handleNekoIdleCat1PlaygroundYarnActivationAck({
    detail: { activationId: 'cycle-2', confirmed: true },
  });
  assert.equal(state.bodies.has('yarn'), false);
  assert.equal(visualCleanups, 2);
});

test('yarn lifecycle rejects stale surface facts and preserves bodies during temporary UI hiding', () => {
  const r = runtime();
  installPlaygroundSetting(r);
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, yarnEnabled: true,
    yarnSurfaceLifecycleSequence: 0, yarnSurfaceUpdatedAt: 0,
  };
  const syncs = [];
  r.context._scheduleNekoIdleCat1PlaygroundYarnSync = (_button, minimized) => {
    syncs.push(minimized);
    return true;
  };
  r.context._handleNekoIdleCat1PlaygroundChatMinimizedState({
    detail: { available: true, minimized: true, lifecycleSequence: 2, timestamp: 200 },
  });
  r.context._handleNekoIdleCat1PlaygroundChatMinimizedState({
    detail: { available: true, minimized: false, lifecycleSequence: 1, timestamp: 300 },
  });
  r.context._handleNekoIdleCat1PlaygroundChatMinimizedState({
    detail: { available: true, minimized: true, lifecycleSequence: 3, timestamp: 250 },
  });
  r.context._handleNekoIdleCat1PlaygroundChatMinimizedState({
    detail: { available: false, minimized: false, reason: 'hide-all', lifecycleSequence: 3, timestamp: 300 },
  });
  assert.deepEqual(syncs, [true, false],
    'a renderer reload may restart its sequence when its timestamp is newer');
  assert.equal(state.yarnSurfaceLifecycleSequence, 1,
    'temporary hiding does not consume the next real surface sequence');
  assert.equal(state.yarnSurfaceUpdatedAt, 300,
    'a rejected older timestamp cannot partially advance the sequence watermark');
});

test('ordinary Visit chat expansion consumes entry restore ownership after minimization', () => {
  const r = runtime();
  installPlaygroundSetting(r);
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, yarnEnabled: false, restoreChatOnExit: true,
    entryChatMinimizedObserved: false, yarnSurfaceLifecycleSequence: 0,
    yarnSurfaceUpdatedAt: 0,
  };
  r.context._scheduleNekoIdleCat1PlaygroundYarnSync = () => false;
  const report = (minimized, timestamp) => {
    r.context._handleNekoIdleCat1PlaygroundChatMinimizedState({
      detail: { available: true, minimized, timestamp },
    });
  };
  report(false, 100);
  assert.equal(state.restoreChatOnExit, true, 'a pre-collapse fact does not consume ownership');
  report(true, 200);
  assert.equal(state.entryChatMinimizedObserved, true);
  report(false, 300);
  assert.equal(state.restoreChatOnExit, false, 'ordinary expansion needs no yarn ACK');
  report(true, 400);
  assert.equal(state.restoreChatOnExit, false, 'later manual minimization stays user-owned');
});

test('Web chat surface expansion consumes Visit entry restore ownership', () => {
  const r = runtime({ web: true });
  installPlaygroundSetting(r);
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, yarnEnabled: false, restoreChatOnExit: true,
    entryChatMinimizedObserved: true, yarnSurfaceLifecycleSequence: 0,
    yarnSurfaceUpdatedAt: 0,
  };
  r.context._scheduleNekoIdleCat1PlaygroundYarnSync = () => false;
  r.context._handleNekoIdleCat1PlaygroundChatSurfaceModeChange({
    detail: { mode: 'compact', timestamp: 300 },
  });
  assert.equal(state.restoreChatOnExit, false);
});

test('yarn target sync uses elapsed time instead of a refresh-rate-dependent frame budget', () => {
  const r = runtime();
  installPlaygroundSetting(r);
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, yarnEnabled: true, yarnSyncToken: 0,
    yarnSyncFrame: 0, yarnSyncTimer: 0, bodies: new Map(),
  };
  r.context._NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS = 900;
  r.context._getNekoIdleCat1PairMoveChatTarget = () => null;
  assert.equal(r.context._scheduleNekoIdleCat1PlaygroundYarnSync(r.button, true), true);
  for (let index = 0; index < 100; index += 1) r.frame(1000 / 240);
  assert.equal(r.resources().frames, 1,
    '100 frames at 240Hz are still inside the 900ms target wait window');
  for (let index = 0; index < 120; index += 1) r.frame(1000 / 240);
  assert.equal(r.resources().frames, 0);
  assert.equal(state.bodies.size, 0);
});

function runtime(options = {}) {
  let time = 1000;
  let sequence = 0;
  let fact = null;
  let revision = 0;
  let appearance = 'cat';
  const listeners = new Map();
  const subscribers = new Set();
  const frames = new Map();
  const timers = new Map();
  const observers = new Set();
  const attrs = new Map([['data-neko-idle-tier', 'cat1']]);
  const containerAttrs = new Map();
  const gate = {};
  const art = {
    src: 'idle.gif', style: style(),
    setAttribute(name, value) { this[name] = value; },
    getAttribute(name) { return this[name] || ''; },
  };
  const container = {
    id: `${options.model || 'live2d'}-return-button-container`,
    parentNode: {}, isConnected: true, classList: new Classes(),
    style: style({ display: 'block', left: `${options.x ?? 300}px`, top: `${options.y ?? 200}px` }),
    getAttribute(name) {
      if (name === 'data-neko-model-cat-transitioning' && gate.return) return 'cat-to-model';
      return containerAttrs.get(name) || null;
    },
    setAttribute(name, value) { containerAttrs.set(name, value); },
    removeAttribute(name) { containerAttrs.delete(name); },
    querySelector(selector) { return selector === '.neko-idle-return-btn' ? button : null; },
    getBoundingClientRect() {
      const x = parseFloat(this.style.left), y = parseFloat(this.style.top);
      return { x, y, left: x, top: y, width: 122, height: 122, right: x + 122, bottom: y + 122 };
    },
  };
  const button = {
    isConnected: true, classList: new Classes(), style: style(),
    getAttribute(name) { return attrs.get(name) || null; },
    setAttribute(name, value) { attrs.set(name, value); },
    querySelector(selector) { return selector === '.neko-idle-return-art' ? art : null; },
  };
  const window = {
    innerWidth: 1200, innerHeight: 900,
    screenX: options.screenX || 0, screenY: options.screenY || 0,
    devicePixelRatio: options.devicePixelRatio || 1,
    nekoDesktopWindowSensingContext: options.web ? undefined : {
      getCurrent: () => fact,
      subscribe(fn) { subscribers.add(fn); return () => subscribers.delete(fn); },
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
    dispatchEvent(event) { [...(listeners.get(event.type) || [])].forEach(fn => fn(event)); },
    requestAnimationFrame(fn) { frames.set(++sequence, fn); return sequence; },
    cancelAnimationFrame(id) { frames.delete(id); },
    setTimeout(fn) { timers.set(++sequence, fn); return sequence; },
    clearTimeout(id) { timers.delete(id); },
    matchMedia: () => ({ matches: !!options.reduceMotion }),
  };
  const context = vm.createContext({
    window, document: { documentElement: {}, querySelectorAll: () => [button] },
    Date: { now: () => time }, performance: { now: () => time },
    CustomEvent: function (type, init) { this.type = type; this.detail = init.detail; },
    MutationObserver: class {
      constructor(fn) { this.fn = fn; }
      observe() { observers.add(this); }
      disconnect() { observers.delete(this); }
    },
    _NEKO_IDLE_TIER_CAT1: 'cat1', _NEKO_GOODBYE_IDLE_APPEARANCE_CAT: 'cat',
    _NEKO_IDLE_TIER_CAT2: 'cat2', _NEKO_IDLE_TIER_CAT3: 'cat3',
    _getNekoGoodbyeIdleAppearance: () => appearance,
    _getActiveNekoIdleReturnTier: () => attrs.get('data-neko-idle-tier'),
    _normalizeNekoIdleReturnTier: value => value,
    _getNekoIdleReturnContainerFromButton: value => value === button ? container : null,
    _getNekoIdleReturnCurrentArtUrl: () => 'idle.gif',
    _getNekoIdleCat1WalkingAssetUrl: () => 'walk.gif',
    _setNekoIdleReturnArtSource: (target, src) => { target.src = src; },
    _isNekoIdleReturnDragActionBlocking: () => !!gate.drag,
    _isAnyNekoIdleReturnDragActionBlocking: () => false,
    _isAnyNekoIdleReturnPending: () => false,
    _isNekoIdlePresentationTransitionActive: () => !!gate.transition,
    _isNekoIdleCompactSurfaceDragging: () => !!gate.compact,
    _isNekoIdleCat1EdgePeekActive: () => !!gate.edge,
    _isAnyNekoIdleCat1IndependentActionActive: () => !!gate.action || !!window.NekoDesktopWindowInteractions?.isActive(),
    _isNekoIdleCat1PositionPresentationBusy: () => !!gate.journey,
    _isNekoIdleCat1PlaygroundEntryOrDropActive: () => !!gate.playground,
    _logNekoIdleReturnDragDebug() {},
    _setNekoIdleCat1PlaygroundBodyPosition: () => {},
    // Isolated position tests stub presentation; shared-art tests install the production hook.
    _syncNekoIdleReturnCurrentArt: () => false,
    // These fixtures exercise physical ownership only. Shared presentation
    // fixtures below install the real eligibility and cancellation hook.
    _syncNekoIdleCat1PlaygroundBasicPresentation() {},
    _stepNekoIdleCat1PlaygroundCircularRollingPosition: () => false,
    _renderNekoIdleCat1PlaygroundCollisionDeformations: () => false,
  });
  // Use the real return guard: it also covers the drag click-suppression flag.
  // Stubbing it as a transition-only flag hides physics/drag handoff regressions.
  const assetSource = fs.readFileSync(path.join(avatar, 'idle-assets-and-question.js'), 'utf8');
  const pendingStart = assetSource.indexOf('function _isNekoIdleReturnPending(');
  vm.runInContext(assetSource.slice(pendingStart, assetSource.indexOf('\n}', pendingStart) + 2), context);
  context._NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS = 'is-thought-bubble-active';
  for (const name of ['_isNekoIdleThoughtBubbleEventTarget', '_isNekoIdleThoughtBubbleEventHit']) {
    loadAvatarFunction({ context }, 'idle-assets-and-question.js', name);
  }
  loadAvatarFunction({ context }, 'idle-drag-and-subactions.js', '_getNekoIdleReturnButtonFromContainer');
  for (const name of ['_getNekoIdleCat1PlaygroundMoveTarget', '_applyNekoIdleCat1PlaygroundMovePosition',
    '_setNekoIdleCat1PlaygroundFixedBodyPosition']) {
    loadAvatarFunction({ context }, 'idle-playground.js', name);
  }
  loadAvatarFunction({ context }, 'idle-actions-and-audio.js', '_isNekoIdleCat1PlaygroundMoveActive');
  loadAvatarFunction({ context }, 'idle-drag-and-subactions.js', '_getNekoIdleNowMs');
  for (const name of ['_syncNekoIdleCat1PlaygroundMovementPause',
    '_syncNekoIdleCat1PlaygroundPointerMovementPause', '_isNekoIdleCat1PlaygroundMovePlanCurrent',
    '_syncNekoIdleCat1PlaygroundSmallMove']) {
    loadAvatarFunction({ context }, 'idle-journey-and-presentation.js', name);
  }
  const playgroundSource = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  for (const name of ['_createNekoIdleDragSampleSession', '_recordNekoIdleDragSample', '_getNekoIdleDragReleaseVelocity',
    '_isNekoIdleReturnCatDragMovement', '_dispatchNekoIdleCat1PlaygroundCatDragFact']) {
    const start = playgroundSource.indexOf(`function ${name}(`);
    vm.runInContext(playgroundSource.slice(start, playgroundSource.indexOf('\n}', start) + 2), context);
  }
  loadAvatarFunction({ context }, 'idle-journey-and-presentation.js', '_dispatchNekoIdleReturnBallManualMove');
  // Adapter tests supply a Playground driver. Gravity may wake this owner,
  // but must never create its own second RAF for an attached body.
  context._startNekoIdleCat1PlaygroundPhysics = () => {
    const state = button.__nekoIdleCat1PlaygroundDropState;
    if (!state || state.frame) return;
    const body = state.bodies.get('cat');
    state.frame = window.requestAnimationFrame(timestamp => {
      state.frame = 0;
      window.NekoDesktopWindowGravity.stepBody(button, body, timestamp);
      if (window.NekoDesktopWindowGravity.isMoving(button)) context._startNekoIdleCat1PlaygroundPhysics();
    });
  };
  runMigratedPartInContext(
    'static/avatar/avatar-ui-buttons/collision-deformation.js',
    context,
    { repoRoot: root },
  ).initCollisionDeformation();
  runMigratedPartInContext(
    'static/avatar/avatar-ui-buttons/idle-desktop-window-gravity.js',
    context,
    { repoRoot: root },
  ).initIdleDesktopWindowGravity();
  runMigratedPartInContext(
    'static/avatar/avatar-ui-buttons/idle-desktop-window-interactions.js',
    context,
    { repoRoot: root },
  ).initIdleDesktopWindowInteractions();
  runMigratedPartInContext(
    'static/avatar/avatar-ui-buttons/idle-desktop-window-top-edge.js',
    context,
    { repoRoot: root },
  ).initIdleDesktopWindowTopEdge();
  runMigratedPartInContext(
    'static/avatar/avatar-ui-buttons/idle-desktop-window-edge-peek.js',
    context,
    { repoRoot: root },
  ).initIdleDesktopWindowEdgePeek();
  // The gravity runner is now owned by the CAT1 Playground lifecycle. These
  // tests exercise that lifecycle unless a test explicitly uses the web path.
  if (!options.web) window.dispatchEvent({
    type: 'neko:idle-cat1-playground-state',
    detail: { active: true, tier: 'cat1' },
  });
  [...timers.values()].forEach(fn => fn());
  timers.clear();
  const api = {
    window, button, container, art, gate, context,
    state: () => window.NekoDesktopWindowGravity?.getState(),
    frame(ms = 16) {
      time += ms;
      const callbacks = [...frames.values()];
      frames.clear();
      callbacks.forEach(fn => fn(time));
    },
    settle() { for (let i = 0; i < 1000 && frames.size; i++) api.frame(); },
    advance(ms) { time += ms; },
    emit(type, detail = {}) { window.dispatchEvent({ type, detail }); },
    rawSample(rect = { x: 200, y: 100, width: 600, height: 650 }, extra = {}) {
      fact = rect === null ? null : {
        status: 'current', sessionId: 'session-1', revision: ++revision,
        timestamp: time, rect, changes: [], ...extra,
      };
      [...subscribers].forEach(fn => fn(fact));
      return fact;
    },
    // Existing physics tests model a deliberate drop at the same time they
    // publish a scene. Keep that explicit release in the fixture; production
    // gravity no longer admits a cat merely because a scene arrives.
    admit() {
      const state = button.__nekoIdleCat1PlaygroundDropState;
      const body = state && state.bodies && state.bodies.get('cat');
      window.NekoDesktopWindowGravity.requestAdmission(button, body || null);
    },
    sample(rect = { x: 200, y: 100, width: 600, height: 650 }, extra = {}, options = {}) {
      const sceneExtra = Object.prototype.hasOwnProperty.call(extra, 'windows') || rect === null
        ? extra
        : { ...extra, windows: [sceneWindow('default', rect)] };
      const wasActive = window.NekoDesktopWindowGravity.isActive();
      const queueBeforeFirstScene = options.admit !== false && !wasActive && fact === null;
      if (queueBeforeFirstScene) api.admit();
      const value = api.rawSample(rect, sceneExtra);
      if (options.admit !== false && value && value.status === 'current'
          && !wasActive && !queueBeforeFirstScene
          && !window.NekoDesktopWindowGravity.isActive()) api.admit();
      return value;
    },
    repeat(value) { [...subscribers].forEach(fn => fn(value)); },
    drag(reason, detail = {}) { api.emit('neko:return-ball-manual-move', { reason, container, ...detail }); },
    setAppearance(value) { appearance = value; },
    remove() {
      container.isConnected = button.isConnected = false;
      [...observers].forEach(observer => observer.fn());
    },
    mutate: () => [...observers].forEach(observer => observer.fn()),
    resources: () => ({ frames: frames.size, observers: observers.size, subscribers: subscribers.size }),
  };
  return api;
}

function contained(state) {
  assert.ok(Number.isFinite(state.x) && Number.isFinite(state.y));
  assert.ok(state.x >= state.bounds.left - 0.001 && state.x <= state.bounds.right + 0.001);
  assert.ok(state.y >= state.bounds.top - 0.001 && state.y <= state.bounds.bottom + 0.001);
  assert.ok(Math.abs(state.vx) <= 1800 && Math.abs(state.vy) <= 1800);
}

function sceneWindow(key, rect, kind = 'external') { return { key: `window-${key}`, kind, rect }; }

function attachPlaygroundBody(r, overrides = {}) {
  const body = {
    id: 'cat', element: r.container,
    x: 300, y: 200, vx: 0, vy: 0,
    grounded: false, dragging: false,
    ...overrides,
  };
  r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, frame: 0,
    disabledCapabilities: new Set(),
    thoughtBubblePointerIds: new Set(),
    bodies: new Map([['cat', body]]),
  };
  return body;
}

function installCatGeometry(r) {
  vm.runInContext(fs.readFileSync(path.join(avatar, 'cat-resource-registry.js'), 'utf8'), r.context);
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  for (const name of ['_normalizeNekoIdleCat1PlaygroundInsetRatio',
    '_normalizeNekoIdleCat1PlaygroundVisibleInsetRatios', '_syncNekoIdleCat1PlaygroundCatVisibleInsets',
    '_getNekoIdleCat1PlaygroundBodyVisibleInsetsPx']) {
    const start = source.indexOf(`function ${name}(`);
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
  }
  r.container.querySelector = () => r.button;
  return r.window.NekoCatResourceRegistry;
}

function loadAvatarFunction(r, file, name) {
  const source = fs.readFileSync(path.join(avatar, file), 'utf8');
  const start = source.indexOf(`function ${name}(`);
  assert.notEqual(start, -1, `${file}: ${name}`);
  vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
}

function installSharedCatPresentation(r, registry = installCatGeometry(r)) {
  const actions = { play: false, eat: false, stretch: false, visual: null, drag: false };
  const effects = { writes: [], ambientSync: [], sleepSync: [], releases: [], journey: 0, audioStops: 0 };
  const ambient = { active: false, token: 7 };
  const sleep = { tier: 'none', token: 0, audio: null };
  r.art.removeAttribute = name => { delete r.art[name]; };
  r.art.closest = () => r.button;
  r.button.closest = () => r.container;
  r.window.location = { href: 'http://localhost/' };
  Object.assign(r.context, {
    URL, clearTimeout: r.window.clearTimeout,
    _NEKO_IDLE_TIER_NONE: 'none', _NEKO_GOODBYE_IDLE_APPEARANCE_CAT: 'cat',
    _NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR: 'data-neko-cat1-play-finishing',
    _NEKO_IDLE_CAT1_PLAY_ASSET_URL: 'play.gif',
    _isNekoGoodbyeIdleBallButton: () => false,
    _setNekoGoodbyeIdleAppearanceForButton() {},
    _isNekoIdleCat1PlaygroundEntryPending: () => false,
    _isNekoIdleCat1PlaygroundDropActive: button => {
      const state = button.__nekoIdleCat1PlaygroundDropState;
      return !!(state && state.active && !state.released);
    },
    _releaseNekoIdleCat1PlaygroundDropLifecycle: (button, reason) => {
      effects.releases.push(reason);
      button.__nekoIdleCat1PlaygroundDropState.active = false;
    },
    _clearNekoIdleThoughtBubble() {}, _clearNekoIdleCat1QuestionMark() {},
    _clearNekoIdleCat1EdgePeekForTierExit() {},
    _cancelNekoIdleCat1EatAction: () => { actions.eat = false; },
    _cancelNekoIdleCat1StretchAction: () => { actions.stretch = false; },
    _cancelNekoIdleCat1PlayAction: () => { actions.play = false; },
    _cancelNekoIdleCat1VisualAction: () => { actions.visual = null; },
    _cancelNekoIdleCat1Journey() {},
    // This fixture owns presentation/physics, not autonomous target scheduling.
    _syncNekoIdleCat1PlaygroundJourney() {},
    _scheduleNekoIdleCat1JourneySync: () => { effects.journey++; },
    _isNekoIdleReturnDragActionActive: () => actions.drag,
    _isAnyNekoIdleReturnDragActionActive: () => actions.drag,
    _forEachNekoIdleReturnButton: callback => callback(r.button),
    _isNekoIdleCat1PlayActionActive: () => actions.play,
    _isNekoIdleCat1EatActionActive: () => actions.eat,
    _isNekoIdleCat1StretchActionActive: () => actions.stretch,
    _isNekoIdleCat1VisualActionActive: () => !!actions.visual,
    _getNekoIdleCat1ActiveVisualActionProfile: () => actions.visual,
    _getNekoIdleVisualActionTier: profile => profile.tier,
    _getNekoIdleCat1VisualActionAssetUrl: () => actions.visual?.src,
    _getNekoIdleCat1EatActionAssetUrl: () => 'eat.gif',
    _getNekoIdleCat1StretchAssetUrl: () => 'stretch.gif',
    _getNekoIdleCat1ArtSource: () => registry.getAppearance('idle.cat1').url,
    _getNekoCatAppearanceUrl: slot => registry.getAppearance(slot, { random: false }).url,
    _getNekoIdleReturnAssetUrl: tier => registry.getAppearance(`idle.${tier}`, { random: false }).url,
    _getNekoIdleCat1RapidDragAssetUrl: () => '',
    _pickNekoIdleReturnDragAssetUrl: tier => registry.getAppearance(`drag.${tier}`, { random: false }).url,
    _NEKO_IDLE_SLEEP_SOUND_BY_TIER: { cat2: { volume: 0.06 }, cat3: { volume: 0.06 } },
    _nekoIdleSleepSoundState: sleep,
    _stopNekoIdleSleepSoundAudio: () => { effects.audioStops++; },
    isNekoIdleCatAudioEnabled: () => true,
    _nekoIdleCat1AmbientSoundState: ambient,
    _stopNekoIdleCat1AmbientSoundAudio: () => { effects.audioStops++; },
    _cleanupNekoIdleArtTransition() {},
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt() {},
    _shouldReduceNekoIdleMotion: () => false,
    _applyNekoIdleCat1PlaygroundBodyRotation() {},
    _getNekoIdleCat1PlaygroundViewportBottomPx: () => r.window.innerHeight,
    _getNekoIdleCat1PlaygroundViewportTopPx: () => 0,
    _getNekoIdleCat1PlaygroundViewportLeftPx: () => 0,
    _getNekoIdleCat1PlaygroundViewportRightPx: () => r.window.innerWidth,
  });
  for (const name of ['_clearNekoIdleHoverPlayback', '_clearNekoIdleGifPlaybackSource',
    '_buildNekoIdleAnimationRestartUrl', '_isNekoIdleAnimationRestartUrlForSource',
    '_getNekoIdleReturnDragActionAssetUrl', '_setNekoIdleReturnDragActionArt',
    '_getNekoIdleReturnCurrentArtUrl']) loadAvatarFunction(r, 'idle-drag-and-subactions.js', name);
  for (const name of ['_stopNekoIdleCat1AmbientSound', '_syncNekoIdleCat1AmbientSoundForTier']) {
    loadAvatarFunction(r, 'idle-actions-and-audio.js', name);
  }
  for (const name of ['_getNekoIdleSleepSoundConfig', '_isNekoIdlePresentationTransitionActive']) {
    loadAvatarFunction(r, 'idle-assets-and-question.js', name);
  }
  for (const name of ['_stopNekoIdleSleepSound', '_syncNekoIdleSleepSoundForTier',
    '_syncNekoIdleCat1PlaygroundStationaryActions', '_syncNekoIdleCat1PlaygroundBasicPresentation']) {
    loadAvatarFunction(r, 'idle-actions-and-audio.js', name);
  }
  const playgroundSource = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  const capabilityStart = playgroundSource.indexOf('const _NEKO_IDLE_CAT1_PLAYGROUND_CAPABILITIES =');
  vm.runInContext(playgroundSource.slice(capabilityStart, playgroundSource.indexOf(';\n', capabilityStart) + 1), r.context);
  for (const name of ['_isAnyNekoIdleCat1PlaygroundDropLifecycleActive', '_isAnyNekoIdleCat1PlaygroundDropActive',
    '_isNekoIdleCat1PlaygroundCatPresentationStable', '_isNekoIdleCat1PlaygroundCapabilityBlocked',
    '_isNekoIdleCat1PlaygroundEntryOrDropActive']) loadAvatarFunction(r, 'idle-playground.js', name);
  const syncSleep = r.context._syncNekoIdleSleepSoundForTier;
  r.context._syncNekoIdleSleepSoundForTier = tier => {
    effects.sleepSync.push(tier);
    syncSleep(tier);
  };
  const syncAmbient = r.context._syncNekoIdleCat1AmbientSoundForTier;
  r.context._syncNekoIdleCat1AmbientSoundForTier = tier => {
    effects.ambientSync.push(tier);
    syncAmbient(tier);
  };
  for (const name of ['_normalizeNekoIdleScreenRect', '_getNekoIdleVisibleElementRect',
    '_setNekoIdleCat1ContainerPosition', '_setNekoIdleReturnArtSource',
    '_syncNekoIdleReturnCurrentArt', '_applyNekoIdleReturnPresentation']) {
    loadAvatarFunction(r, 'idle-journey-and-presentation.js', name);
  }
  const setArt = r.context._setNekoIdleReturnArtSource;
  r.context._setNekoIdleReturnArtSource = (...args) => {
    effects.writes.push(args[1]);
    return setArt(...args);
  };
  for (const name of ['_syncNekoIdleCat1PlaygroundCatGeometry', '_updateNekoIdleCat1PlaygroundBodyBounds',
    '_setNekoIdleCat1PlaygroundBodyPosition']) loadAvatarFunction(r, 'idle-playground.js', name);
  return { registry, actions, effects, ambient, sleep };
}

function installSharedPlaygroundPhysics(r) {
  Object.assign(r.context, {
    _shouldNekoIdleCat1PlaygroundBodySettleRotation: () => true,
    _stepNekoIdleCat1PlaygroundBodyRestRotation: () => false,
    _isNekoIdleCat1PlaygroundBodyRotating: () => false,
    _isNekoIdleCat1PlaygroundBodySettlingRotation: () => false,
    _isNekoIdleCat1PlaygroundBodyRestRotationPending: () => false,
    _resolveNekoIdleCat1PlaygroundBodyCollisions: () => false,
    _installNekoIdleCat1PlaygroundPointerListeners() {},
    _beginNekoIdleCat1PlaygroundCollisionDeformation: () => false,
    _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING: 0.99,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING: 0.9,
    _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION: 0.42,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION: 0.52,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC: 38,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC: 3,
  });
  for (const name of ['_stepNekoIdleCat1PlaygroundPhysics', '_startNekoIdleCat1PlaygroundPhysics']) {
    loadAvatarFunction(r, 'idle-playground.js', name);
  }
  loadAvatarFunction(r, 'idle-playground.js', '_setNekoIdleCat1PlaygroundFixedBodyPosition');
}

function installRealArtTransitionTimers(r) {
  const timers = new Map();
  let sequence = 0;
  r.context.setTimeout = callback => { timers.set(++sequence, callback); return sequence; };
  r.context.clearTimeout = id => timers.delete(id);
  r.context._NEKO_IDLE_RETURN_TRANSITION_MS = 100;
  r.context.document.createElement = () => ({
    setAttribute(name, value) { this[name] = value; },
    removeAttribute(name) { delete this[name]; },
  });
  r.button.appendChild = child => { child.parentNode = r.button; };
  r.button.removeChild = child => { child.parentNode = null; };
  loadAvatarFunction(r, 'idle-drag-and-subactions.js', '_cleanupNekoIdleArtTransition');
  return timers;
}

for (const owner of ['same-source', 'hover']) for (const delivery of ['timer', 'preload']) {
  test(`shared ${owner} recovery cancels a conflicting real ${delivery} transition before its late commit`, async () => {
    const r = runtime({ web: true });
    const { registry } = installSharedCatPresentation(r);
    attachPlaygroundBody(r, { width: 122, height: 122, grounded: owner === 'hover' });
    const timers = installRealArtTransitionTimers(r);
    const current = registry.getAppearance(owner === 'hover' ? 'click.cat1' : 'playground.cat1.air').url;
    const conflicting = registry.getAppearance('idle.cat1').url;
    r.art.src = current;
    let commits = 0;
    r.context._setNekoIdleReturnArtSource(r.art, conflicting, 'cat1', {
      animate: true, restartAnimation: delivery === 'preload', playbackToken: 74,
      onTransitionEnd: () => { commits++; },
    });
    const timerId = r.art.__nekoIdleTransitionTimer;
    const lateFinish = timers.get(timerId);
    const nextArt = r.art.__nekoIdleTransitionNext;
    const preload = r.art.__nekoIdleTransitionPreload;
    if (owner === 'hover') Object.assign(r.art, {
      __nekoIdleHoverSrc: current, __nekoIdleHoverTier: 'cat1', __nekoIdleHoverToken: 42,
      __nekoIdleHoverTimer: 91, __nekoIdleHoverStartedAt: 800,
    });
    if (delivery === 'preload') {
      assert.ok(preload, 'restart-image delivery must create a preload before testing its cleanup');
      // The old timer is already waiting for a successfully loaded restart image.
      lateFinish();
      preload.onload();
    }
    assert.equal(r.context._syncNekoIdleReturnCurrentArt(r.button), false,
      'recovery must retain the current image rather than restart it');
    // Even a callback already queued by the browser cannot regain ownership.
    lateFinish();
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(r.art.src, current);
    assert.equal(commits, 0);
    assert.equal(r.art.__nekoIdleTransitionTo, '');
    assert.equal(timers.has(timerId), false);
    assert.equal(nextArt.parentNode, null);
    if (delivery === 'preload') {
      assert.equal(preload.onload, null);
      assert.equal(preload.src, undefined);
    }
    if (owner === 'hover') {
      assert.equal(r.art.__nekoIdleHoverToken, 42);
      assert.equal(r.art.__nekoIdleHoverTimer, 91);
      assert.equal(r.art.__nekoIdleHoverStartedAt, 800);
    }
  });
}

test('shared recovery preserves a matching real transition and its restart entry through preload completion', async () => {
  const r = runtime({ web: true });
  const { registry } = installSharedCatPresentation(r);
  attachPlaygroundBody(r, { width: 122, height: 122, grounded: false });
  const timers = installRealArtTransitionTimers(r);
  const target = registry.getAppearance('playground.cat1.air').url;
  r.art.src = registry.getAppearance('idle.cat1').url;
  let commits = 0;
  r.context._setNekoIdleReturnArtSource(r.art, target, 'cat1', {
    animate: true, restartAnimation: true, playbackToken: 75,
    onTransitionEnd: () => { commits++; },
  });
  const timerId = r.art.__nekoIdleTransitionTimer;
  const nextArt = r.art.__nekoIdleTransitionNext;
  const preload = r.art.__nekoIdleTransitionPreload;
  for (let index = 0; index < 3; index++) {
    assert.equal(r.context._syncNekoIdleReturnCurrentArt(r.button), false);
    assert.equal(r.art.__nekoIdleTransitionTimer, timerId);
    assert.equal(r.art.__nekoIdleTransitionNext, nextArt);
    assert.equal(r.art.__nekoIdleTransitionPreload, preload);
  }
  timers.get(timerId)();
  preload.onload();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(r.art.src, r.context._buildNekoIdleAnimationRestartUrl(target, 75));
  assert.equal(commits, 1);
  assert.equal(nextArt.parentNode, null);
  assert.equal(r.art.__nekoIdleTransitionTo, '');
});

test('shared physical recovery invalidates an older real GIF playback promise', async () => {
  const r = runtime({ web: true });
  const { registry } = installSharedCatPresentation(r);
  attachPlaygroundBody(r, { width: 122, height: 122, grounded: false });
  let finishPlayback;
  r.context._getNekoIdleGifPlaybackSource = () => new Promise(resolve => { finishPlayback = resolve; });
  for (const name of ['_normalizeNekoIdleGifPlaybackRate', '_applyNekoIdleGifPlaybackRate']) {
    loadAvatarFunction(r, 'idle-drag-and-subactions.js', name);
  }
  const oldSource = registry.getAppearance('movement.cat1.walking').url;
  r.art.src = oldSource;
  r.context._applyNekoIdleGifPlaybackRate(r.art, oldSource, 1.5);
  const oldToken = r.art.__nekoIdleGifPlaybackToken;
  r.context._syncNekoIdleReturnCurrentArt(r.button);
  assert.ok(r.art.__nekoIdleGifPlaybackToken > oldToken);
  const expected = registry.getAppearance('playground.cat1.air').url;
  assert.equal(r.art.src, expected);
  finishPlayback('blob:late-walking-playback');
  await Promise.resolve();
  assert.equal(r.art.src, expected);
  assert.equal(r.art.__nekoIdleGifPlaybackBaseSrc, '');
});

test('real tier presentation preserves the Playground body, motion and pending or active input across all three tiers', () => {
  for (const web of [false, true]) for (const gesture of ['none', 'pending', 'active']) {
    const r = runtime({ web });
    const { registry, effects, ambient } = installSharedCatPresentation(r);
    const held = gesture !== 'none';
    const body = attachPlaygroundBody(r, { width: 122, height: 122, vx: 80, vy: 40, dragging: held });
    const state = r.button.__nekoIdleCat1PlaygroundDropState;
    Object.assign(state, { container: r.container, token: 7, pointerId: held ? 12 : null,
      pointerBodyId: held ? 'cat' : '', draggingBodyId: gesture === 'active' ? 'cat' : '',
      pointerOffsetX: 25, pointerOffsetY: 45 });
    const input = state.pointerHandlers = [{ type: 'pointermove' }];
    const samples = state.lastPointerSamples = [{ screenX: 300, screenY: 200, time: 1000 }];
    if (!web) r.sample();
    const owner = r.state()?.windowKey;
    for (const tier of ['cat2', 'cat3', 'cat1']) {
      const before = { x: body.x, y: body.y, vx: body.vx, vy: body.vy };
      r.context._applyNekoIdleReturnPresentation(r.button, tier);
      assert.equal(state.active, true);
      assert.equal(state.token, 7);
      assert.equal(state.bodies.get('cat'), body);
      assert.equal(state.pointerHandlers, input);
      assert.equal(state.pointerId, held ? 12 : null);
      assert.equal(state.pointerBodyId, held ? 'cat' : '');
      assert.equal(state.draggingBodyId, gesture === 'active' ? 'cat' : '');
      assert.equal(state.lastPointerSamples, samples);
      assert.deepEqual([state.pointerOffsetX, state.pointerOffsetY], [25, 45]);
      assert.deepEqual({ x: body.x, y: body.y, vx: body.vx, vy: body.vy }, before);
      assert.equal(r.button.getAttribute('data-neko-idle-tier'), tier);
      assert.equal(r.container.getAttribute('data-neko-idle-tier'), tier);
      const slot = gesture === 'active' ? `drag.${tier}` :
        tier === 'cat1' ? 'playground.cat1.air' : `idle.${tier}`;
      assert.equal(r.art.src, registry.getAppearance(slot, { random: false }).url);
      if (!web) assert.equal(r.state().windowKey, owner);
      if (!held) {
        body.grounded = true;
        r.context._syncNekoIdleReturnCurrentArt(r.button);
        assert.equal(r.art.src, registry.getAppearance(`idle.${tier}`).url);
        body.grounded = false;
      }
    }
    assert.deepEqual(effects.ambientSync, ['cat2', 'cat3', 'cat1']);
    assert.equal(ambient.active, false, 'tier changes cannot qualify the moving or held cat');
    assert.equal(effects.journey, 0, 'preserving the session cannot start ordinary journey');
    assert.deepEqual(effects.releases, []);
  }
});

test('same-tier Playground presentation and physics refresh keep airborne ambient inactive without restarting audio', () => {
  const r = runtime({ web: true });
  const { ambient, effects } = installSharedCatPresentation(r);
  attachPlaygroundBody(r, { width: 122, height: 122, grounded: false });
  for (let i = 0; i < 8; i++) {
    r.context._applyNekoIdleReturnPresentation(r.button, 'cat1');
    r.context._syncNekoIdleReturnCurrentArt(r.button);
  }
  assert.equal(ambient.active, false);
  assert.equal(ambient.token, 7);
  assert.equal(effects.audioStops, 0);
  assert.deepEqual(effects.ambientSync, []);
  assert.deepEqual(effects.sleepSync, []);
  assert.equal(effects.journey, 0);
});

for (const kind of ['hover', 'visual', 'restart', 'patched']) {
  test(`multi-frame Playground physics preserves ${kind} playback while another body moves`, () => {
    const r = runtime({ web: true });
    const { registry, actions, effects, ambient } = installSharedCatPresentation(r);
    installSharedPlaygroundPhysics(r);
    const src = registry.getAppearance(kind === 'hover' ? 'click.cat1' : 'action.cat1.happy').url;
    r.art.src = kind === 'restart' ? r.context._buildNekoIdleAnimationRestartUrl(src, 19) : src;
    if (kind === 'patched') {
      r.art.src = 'blob:patched-action';
      r.art.__nekoIdleGifPlaybackBaseSrc = src;
      r.art.__nekoIdleGifPlaybackRate = 2;
      r.art.__nekoIdleGifPlaybackToken = 41;
    }
    const hull = registry.getAppearanceVisibleInsets(src);
    const body = attachPlaygroundBody(r, { width: 122, height: 122, grounded: true,
      y: 900 - 122 * (1 - hull.bottom), visibleInsetRatios: hull });
    const state = r.button.__nekoIdleCat1PlaygroundDropState;
    Object.assign(state, { token: 1, phase: 'settled', lastTickAt: 1000,
      gravityPxPerSecond2: 2600, maxDeltaMs: 50 });
    const prop = { id: 'test-prop', element: { style: style() }, x: 800, y: 80,
      width: 50, height: 50, vx: 10, vy: 0, grounded: false, dragging: false };
    state.bodies.set(prop.id, prop);
    if (kind === 'hover') Object.assign(r.art, {
      __nekoIdleHoverSrc: src, __nekoIdleHoverTier: 'cat1', __nekoIdleHoverToken: 23,
      __nekoIdleHoverTimer: 91, __nekoIdleHoverStartedAt: 800,
    });
    else actions.visual = { tier: 'cat1', src };
    const snapshot = { src: r.art.src, hoverToken: r.art.__nekoIdleHoverToken,
      hoverTimer: r.art.__nekoIdleHoverTimer, hoverStart: r.art.__nekoIdleHoverStartedAt,
      gifToken: r.art.__nekoIdleGifPlaybackToken, gifRate: r.art.__nekoIdleGifPlaybackRate };
    r.context._syncNekoIdleCat1PlaygroundBasicPresentation(r.button);
    const eligibilityToken = ambient.token;
    const audioStops = effects.audioStops;
    r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
    for (let index = 0; index < 12; index++) {
      r.frame();
      r.context._applyNekoIdleReturnPresentation(r.button, 'cat1');
      assert.deepEqual({ src: r.art.src, hoverToken: r.art.__nekoIdleHoverToken,
        hoverTimer: r.art.__nekoIdleHoverTimer, hoverStart: r.art.__nekoIdleHoverStartedAt,
        gifToken: r.art.__nekoIdleGifPlaybackToken, gifRate: r.art.__nekoIdleGifPlaybackRate }, snapshot,
      `${kind}: physical frames and same-tier presentation must retain the existing playback`);
      assert.equal(body.grounded, true);
    }
    assert.ok(prop.y > 80, 'the real Playground loop must continue simulating the other body');
    assert.ok(state.frame, 'the loop must remain active independently of the settled cat');
    assert.deepEqual(effects.writes, []);
    assert.ok(effects.ambientSync.every(tier => tier === 'cat1'));
    assert.equal(ambient.active, true, 'the stable cat remains eligible while the other body moves');
    assert.equal(ambient.token, eligibilityToken, 'idempotent sync cannot restart the response generation');
    assert.equal(effects.audioStops, audioStops);
  });
}

test('Playground physics restores air and idle art across an external support loss and landing', () => {
  const r = runtime({ web: true, reduceMotion: true });
  const { registry, effects, ambient } = installSharedCatPresentation(r);
  installSharedPlaygroundPhysics(r);
  const idleSrc = registry.getAppearance('idle.cat1').url;
  const airSrc = registry.getAppearance('playground.cat1.air').url;
  r.art.src = idleSrc;
  const hull = registry.getAppearanceVisibleInsets(idleSrc);
  const body = attachPlaygroundBody(r, { width: 122, height: 122, grounded: true,
    y: 500, visibleInsetRatios: hull });
  const state = r.button.__nekoIdleCat1PlaygroundDropState;
  Object.assign(state, { token: 1, phase: 'settled', lastTickAt: 1000,
    gravityPxPerSecond2: 2600, maxDeltaMs: 50 });
  r.context._syncNekoIdleReturnCurrentArt(r.button);
  // Window owners can mark the cat airborne before the next Playground frame.
  body.grounded = false;
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  r.frame();
  assert.equal(r.art.src, airSrc, 'the first frame after losing support must show the airborne pose');
  r.settle();
  assert.equal(body.grounded, true);
  assert.equal(r.art.src, idleSrc);
  assert.equal(body.visibleInsetRatios, hull);
  assert.equal(state.frame, 0);
  assert.deepEqual(effects.writes, [airSrc, idleSrc]);
  assert.equal(ambient.active, true, 'landing restores eligibility without replaying audio');
  assert.deepEqual(effects.ambientSync, ['cat1']);
});

function pinnedPlatformRuntime(top = 204) {
  const r = runtime();
  const { registry, effects } = installSharedCatPresentation(r);
  installSharedPlaygroundPhysics(r);
  const panel = { ...sceneWindow(1, { x: 100, y: top, width: 900, height: 300 }, 'app'), collisionOnly: true };
  const idle = registry.getAppearance('idle.cat1').url;
  const hull = registry.getAppearanceVisibleInsets(idle);
  r.art.src = idle;
  const body = attachPlaygroundBody(r, { width: 122, height: 122, x: 300, vx: 228,
    y: panel.rect.y - 122 * (1 - hull.bottom), grounded: true, presentationGrounded: true,
    visibleInsetRatios: hull });
  const state = r.button.__nekoIdleCat1PlaygroundDropState;
  Object.assign(state, { token: 1, phase: 'settled', gravityPxPerSecond2: 2600, maxDeltaMs: 50 });
  r.rawSample(panel.rect, { windows: [panel] });
  return { r, body, panel, state, effects, registry };
}

test('a desktop cat slides on a pinned top without bouncing back into its airborne hull', () => {
  const { r, body, panel, state, effects } = pinnedPlatformRuntime();
  const impacts = [];
  r.window.nekoCatMind = { recordCatImpact: value => impacts.push(value) };
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  state.lastTickAt = r.context.performance.now();
  // A 19.1 ms frame adds 49.66 px/s, enough to falsely bounce a resting cat.
  for (const ms of [19.1, 19.4, 16.7, 33.3, 50]) {
    r.frame(ms);
    r.rawSample(panel.rect, { windows: [panel] });
    assert.equal(body.grounded, true);
    assert.equal(body.vy, 0);
    assert.equal(body.y + body.height * (1 - body.visibleInsetRatios.bottom), panel.rect.y);
  }
  assert.ok(body.x > 300 && body.vx > 0 && body.vx < 228);
  r.settle();
  assert.equal(body.vx, 0);
  assert.equal(state.frame, 0);
  assert.deepEqual(impacts, []);
  assert.deepEqual(effects.writes, [], 'the cat must retain its resting art while sliding');
  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  assert.equal(body.grounded, false);
  assert.ok(state.frame);
});

for (const direction of [-1, 1]) {
  test(`sliding off the ${direction < 0 ? 'left' : 'right'} end of a pinned window resumes the fall without a launch`, () => {
    for (const facingRight of [false, true]) {
      const { r, body, panel, registry } = pinnedPlatformRuntime();
      r.button.classList.toggle('is-cat1-facing-right', facingRight);
      const hull = body.visibleInsetRatios = registry.getAppearanceVisibleInsets(r.art.src, { facingRight });
      body.vx = direction * 120;
      body.x = direction < 0
        ? panel.rect.x - body.width * (1 - hull.right) + 1
        : panel.rect.x + panel.rect.width - body.width * hull.left - 1;
      r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
      r.frame(0);
      r.frame(19);
      assert.equal(body.grounded, false);
      r.rawSample(panel.rect, { windows: [panel] });
      r.frame(19);
      assert.ok(body.vy > 0 && body.vy < 100);
      assert.ok(body.vx * direction > 0 && body.vx * direction < 120);
    }
  });
}

test('a yarn collision reversing the cat on the exit frame keeps the airborne hull clear of the corner', () => {
  const { r, body, panel, registry, state } = pinnedPlatformRuntime();
  Object.assign(r.context, {
    _normalizeNekoIdleCat1PlaygroundBodyMass: () => 1,
    _setNekoIdleCat1PairMoveChatPosition() {},
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC: 220,
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION: 0.48,
  });
  for (const name of ['_getNekoIdleCat1PlaygroundBodyCollisionRect', '_clampNekoIdleCat1PlaygroundBodyToBounds',
    '_resolveNekoIdleCat1PlaygroundBodyCollisionPair', '_resolveNekoIdleCat1PlaygroundBodyCollisions']) {
    loadAvatarFunction(r, 'idle-playground.js', name);
  }
  r.button.classList.toggle('is-cat1-facing-right', true);
  const hull = body.visibleInsetRatios = registry.getAppearanceVisibleInsets(r.art.src, { facingRight: true });
  const edge = panel.rect.x + panel.rect.width;
  body.x = edge - body.width * hull.left - 1;
  body.vx = 120;
  // In 19 ms the two bodies close the 5 px gap just as the cat clears the right edge.
  state.bodies.set('yarn', { id: 'yarn', element: { style: style() }, width: 50, height: 50,
    x: body.x + body.width * (1 - hull.right) + 5, y: body.y + 40, vx: -200, vy: 0, grounded: false });
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  r.frame(0);
  r.frame(19);
  assert.equal(body.grounded, false);
  assert.ok(body.vx < 0, 'the yarn reverses the slide before the pose changes');
  assert.ok(body.x + body.width * body.visibleInsetRatios.left >= edge);
  const rebound = body.vx;
  r.rawSample(panel.rect, { windows: [panel] });
  assert.equal(body.vx, rebound);
  assert.equal(body.vy, 0);
});

test('a falling desktop cat can bounce and settle on a pinned top at 30 fps', () => {
  const { r, body, panel, state, registry } = pinnedPlatformRuntime(550);
  r.art.src = registry.getAppearance('playground.cat1.air').url;
  Object.assign(body, { y: 200, vx: 0, vy: 0, grounded: false, presentationGrounded: false,
    visibleInsetRatios: registry.getAppearanceVisibleInsets(r.art.src) });
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  let bounced = false;
  for (let i = 0; i < 90; i++) {
    r.frame(1000 / 30);
    if (body.vy < -100) bounced = true;
  }
  assert.ok(bounced);
  assert.equal(body.grounded, true);
  assert.equal(body.y + body.height * (1 - body.visibleInsetRatios.bottom), panel.rect.y);
  assert.equal(state.frame, 0);
});

test('a landing hull that loses a narrow window platform keeps the real Playground loop alive', () => {
  const r = runtime({ reduceMotion: true });
  const { registry, effects } = installSharedCatPresentation(r);
  installSharedPlaygroundPhysics(r);
  const airSrc = registry.getAppearance('playground.cat1.air').url;
  const idleSrc = registry.getAppearance('idle.cat1').url;
  const air = registry.getAppearanceVisibleInsets(airSrc);
  r.art.src = airSrc;
  const body = attachPlaygroundBody(r, { width: 122, height: 122, x: 300,
    y: 550 - 122 * (1 - air.bottom) - 1, grounded: false, vy: 100,
    visibleInsetRatios: air });
  const state = r.button.__nekoIdleCat1PlaygroundDropState;
  Object.assign(state, { token: 1, phase: 'dropping', lastTickAt: 1000,
    gravityPxPerSecond2: 2600, maxDeltaMs: 50 });
  const background = sceneWindow('background', { x: 200, y: 100, width: 600, height: 650 });
  const platform = sceneWindow('thin-platform', { x: 396, y: 550, width: 4, height: 100 });
  r.sample(background.rect, { windows: [platform, background] });
  assert.equal(r.state().windowKey, background.key);
  r.frame();
  assert.equal(r.art.src, idleSrc, 'the larger airborne hull initially lands on the real platform');
  assert.equal(body.grounded, false, 'the smaller idle hull no longer reaches the narrow platform');
  assert.ok(state.frame > 0, 'geometry can change support after the original integration has settled');
  assert.ok(r.resources().frames > 0, 'that changed support must schedule another physical frame');
  assert.equal(state.phase, 'dropping');
  const lostSupportY = body.y;
  r.frame();
  assert.equal(r.art.src, airSrc);
  assert.ok(body.y > lostSupportY);
  assert.ok(body.vy > 0);
  r.settle();
  assert.equal(body.grounded, true);
  assert.equal(r.art.src, idleSrc);
  assert.equal(body.visibleInsetRatios, registry.getAppearanceVisibleInsets(idleSrc));
  assert.equal(state.frame, 0);
  assert.equal(r.state().phase, 'resting');
  assert.equal(r.state().windowKey, background.key);
  assert.ok(Math.abs(body.y - body.floorY) < 0.001);
  assert.deepEqual(effects.writes, [idleSrc, airSrc, idleSrc, airSrc, idleSrc],
    'each real support change updates the pose once before the cat reaches the background floor');
});

test('the real question-block exit releases Playground before resolving the ordinary idle art', () => {
  const r = runtime({ web: true });
  const { registry, effects } = installSharedCatPresentation(r);
  const body = attachPlaygroundBody(r, { width: 122, height: 122, x: 500, y: 400 });
  const state = r.button.__nekoIdleCat1PlaygroundDropState;
  state.start = { bodies: { cat: { x: 300, y: 200 } } };
  r.art.src = registry.getAppearance('playground.cat1.air').url;
  Object.assign(r.context, {
    _dispatchNekoIdleCat1PlaygroundQuestionBlockClick() {},
    _stopNekoIdleCat1PlaygroundPhysics() {},
    _clearNekoIdleCat1PlaygroundPointerListeners() {},
  });
  for (const name of ['_restoreNekoIdleCat1PlaygroundStartPositions',
    '_handleNekoIdleCat1PlaygroundQuestionBlockCloneClick']) {
    loadAvatarFunction(r, 'idle-assets-and-question.js', name);
  }
  const seen = [];
  const sync = r.context._syncNekoIdleReturnCurrentArt;
  r.context._syncNekoIdleReturnCurrentArt = (...args) => {
    seen.push(state.active);
    return sync(...args);
  };
  assert.equal(r.context._handleNekoIdleCat1PlaygroundQuestionBlockCloneClick(r.button, {}, {
    preventDefault() {}, stopPropagation() {},
  }), true);
  assert.deepEqual(seen, [false], 'restore must resolve after the old physical pose stops owning the cat');
  assert.deepEqual(effects.releases, ['question-block-click']);
  assert.deepEqual([body.x, body.y, body.vx, body.vy], [300, 200, 0, 0]);
  assert.equal(r.art.src, registry.getAppearance('idle.cat1').url);
});

test('cat art and facing changes keep the painted edges against the same window walls', () => {
  const r = runtime();
  const registry = installCatGeometry(r);
  const body = attachPlaygroundBody(r, { width: 122, height: 122 });
  r.art.src = registry.getAppearance('playground.cat1.air', { random: false }).url;
  r.sample(); r.settle();
  const floor = 750;
  const manifest = JSON.parse(fs.readFileSync(path.join(
    root,
    'static/assets/cat-resources/appearance/dev_neko/manifest.json',
  ), 'utf8'));
  const actionSlots = Object.keys(manifest.slots).filter((slot) => slot.startsWith('action.cat1.'));
  for (const slot of ['playground.cat1.air', 'idle.cat1', 'idle.cat2', 'idle.cat3',
    'movement.cat1.walking', ...actionSlots]) {
    r.art.src = registry.getAppearance(slot, { random: false }).url;
    for (const mirrored of [false, true]) {
      r.button.classList.toggle('is-cat1-facing-right', mirrored);
      r.mutate();
      assert.equal(r.state().phase, 'resting', `${slot}: changing art preserves support`);
      r.settle();
      const hull = registry.getAppearanceVisibleInsets(r.art.src, { facingRight: mirrored });
      assert.equal(body.visibleInsetRatios, hull);
      assert.ok(Math.abs(body.y + 122 * (1 - hull.bottom) - floor) < 0.01, `${slot}: feet touch floor`);
      body.x = -1000;
      r.window.NekoDesktopWindowGravity.syncBody(body);
      assert.ok(Math.abs(body.x + 122 * hull.left - 200) < 0.01, `${slot}: left wall`);
      body.x = 2000;
      r.window.NekoDesktopWindowGravity.syncBody(body);
      assert.ok(Math.abs(body.x + 122 * (1 - hull.right) - 800) < 0.01, `${slot}: right wall`);
      assert.equal(body.vx, 0, 'changing art or facing must not throw the cat');
      assert.equal(body.vy, 0);
    }
  }
});

test('patched GIF playback retains the base asset hull and wide action art may extend past its layout box', () => {
  const r = runtime();
  const registry = installCatGeometry(r);
  const body = attachPlaygroundBody(r, { width: 122, height: 122 });
  const url = registry.getAppearance('action.cat1.play_yarn', { random: false }).url;
  r.art.src = 'blob:patched-gif';
  r.art.__nekoIdleGifPlaybackBaseSrc = url;
  const insets = r.context._getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body);
  assert.ok(insets.left < 0 && insets.right < 0, '175% art remains part of the collision hull');
  assert.equal(body.visibleInsetRatios, registry.getAppearanceVisibleInsets(url));
  const cachedHull = body.visibleInsetRatios;
  r.context._getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body);
  assert.equal(body.visibleInsetRatios, cachedHull, 'unchanged frames keep the same hull identity');
});

test('changing a desktop cat sprite preserves its support, while a held drag keeps its pointer position', () => {
  const r = runtime();
  const registry = installCatGeometry(r);
  r.art.src = registry.getAppearance('idle.cat1', { random: false }).url;
  const idle = registry.getAppearanceVisibleInsets(r.art.src);
  const body = attachPlaygroundBody(r, { width: 122, height: 122, grounded: true,
    x: -122 * idle.left, wallLeft: -122 * idle.left,
    y: 900 - 122 * (1 - idle.bottom), vx: 8, vy: 0, visibleInsetRatios: idle });
  r.art.src = registry.getAppearance('movement.cat1.walking', { random: false }).url;
  r.context._getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body);
  assert.ok(Math.abs(body.x + 122 * body.visibleInsetRatios.left) < 0.001);
  assert.ok(Math.abs(body.y + 122 * (1 - body.visibleInsetRatios.bottom) - 900) < 0.001);
  assert.equal(body.vx, 8);
  assert.equal(body.vy, 0);
  assert.equal(body.grounded, true);
  body.dragging = true;
  const held = { x: body.x, y: body.y };
  r.art.src = registry.getAppearance('playground.cat1.air', { random: false }).url;
  r.context._getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body);
  assert.deepEqual({ x: body.x, y: body.y }, held);
});

test('an immediate body write after an art change uses the new hull before MutationObserver runs', () => {
  const r = runtime();
  const registry = installCatGeometry(r);
  const body = attachPlaygroundBody(r, { width: 122, height: 122 });
  r.art.src = registry.getAppearance('playground.cat1.air', { random: false }).url;
  r.sample(); r.settle();
  r.art.src = registry.getAppearance('movement.cat1.walking', { random: false }).url;
  r.window.NekoDesktopWindowGravity.syncBody(body);
  assert.equal(r.state().phase, 'resting');
  assert.ok(Math.abs(body.y + 122 * (1 - body.visibleInsetRatios.bottom) - 750) < 0.001);
  assert.equal(body.vy, 0);
});

test('a Web Playground landing applies idle art geometry before its final animation frame stops', () => {
  for (const side of ['left', 'right']) for (const facingRight of [false, true]) {
    const r = runtime({ web: true });
    const registry = installCatGeometry(r);
    const airUrl = registry.getAppearance('playground.cat1.air', { random: false }).url;
    const idleUrl = registry.getAppearance('idle.cat1', { random: false }).url;
    const air = registry.getAppearanceVisibleInsets(airUrl, { facingRight });
    const idle = registry.getAppearanceVisibleInsets(idleUrl, { facingRight });
    r.art.src = airUrl;
    r.button.classList.toggle('is-cat1-facing-right', facingRight);
    const body = attachPlaygroundBody(r, { width: 122, height: 122,
      x: side === 'left' ? -122 * air.left : 1200 - 122 * (1 - air.right),
      y: 900 - 122 * (1 - air.bottom) - 12, visibleInsetRatios: air });
    Object.assign(body, {
      collisionDeformationProfile: { strength: 1, renderMode: 'legacy-child' },
      collisionDeformationElement: r.button,
    });
    const state = r.button.__nekoIdleCat1PlaygroundDropState;
    Object.assign(state, { token: 1, phase: 'dropping', gravityPxPerSecond2: 2600,
      maxDeltaMs: 50, lastTickAt: 1000 });
    Object.assign(r.context, {
      _getNekoIdleCat1PlaygroundViewportBottomPx: () => 900,
      _getNekoIdleCat1PlaygroundViewportTopPx: () => 0,
      _getNekoIdleCat1PlaygroundViewportLeftPx: () => 0,
      _getNekoIdleCat1PlaygroundViewportRightPx: () => 1200,
      _shouldNekoIdleCat1PlaygroundBodySettleRotation: () => true,
      _stepNekoIdleCat1PlaygroundBodyRestRotation: () => false,
      _isNekoIdleCat1PlaygroundBodyRotating: () => false,
      _isNekoIdleCat1PlaygroundBodySettlingRotation: () => false,
      _isNekoIdleCat1PlaygroundBodyRestRotationPending: () => false,
      _resolveNekoIdleCat1PlaygroundBodyCollisions: () => false,
      _installNekoIdleCat1PlaygroundPointerListeners: () => {},
      _getNekoIdleReturnAssetUrl: () => idleUrl,
      _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING: 0.99,
      _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING: 0.9,
      _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION: 0.42,
      _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION: 0.52,
      _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC: 38,
      _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC: 3,
      _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_OWNER: 'idle-cat1-playground',
    });
    installSharedCatPresentation(r, registry);
    const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
    for (const name of ['_updateNekoIdleCat1PlaygroundBodyBounds',
      '_setNekoIdleCat1PlaygroundBodyPosition', '_applyNekoIdleCat1PlaygroundBodyRotation',
      '_beginNekoIdleCat1PlaygroundCollisionDeformation',
      '_renderNekoIdleCat1PlaygroundBodyCollisionDeformation',
      '_renderNekoIdleCat1PlaygroundCollisionDeformations',
      '_stepNekoIdleCat1PlaygroundPhysics']) {
      const start = source.indexOf(`function ${name}(`);
      vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
    }
    const journey = fs.readFileSync(path.join(avatar, 'idle-journey-and-presentation.js'), 'utf8');
    const positionStart = journey.indexOf('function _setNekoIdleCat1ContainerPosition(');
    vm.runInContext(journey.slice(positionStart, journey.indexOf('\n}', positionStart) + 2), r.context);
    r.advance(16);
    r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, 1016);
    let sawLandingDeformation = false;
    let sawIdleArtDeformation = false;
    for (let i = 0; i < 120 && state.frame; i++) {
      r.frame();
      if (!r.button.classList.contains('is-neko-collision-deforming')) continue;
      sawLandingDeformation = true;
      assert.equal(r.button.style.getPropertyValue('--neko-collision-origin-y'), `${(1 - body.visibleInsetRatios.bottom) * 100}%`);
      if (r.art.src === idleUrl) sawIdleArtDeformation = true;
    }
    assert.equal(state.frame, 0, 'landing must finish without keeping an extra RAF alive');
    assert.equal(sawLandingDeformation, true, 'Web Playground floor impacts deform the cat');
    assert.equal(sawIdleArtDeformation, true, 'deformation survives the air-to-idle GIF switch');
    assert.equal(state.phase, 'settled');
    assert.equal(r.art.src, idleUrl);
    assert.equal(body.visibleInsetRatios, idle, 'no later bounds read or observer should be needed');
    assert.equal(body.grounded, true);
    assert.equal(body.vx, 0);
    assert.equal(body.vy, 0);
    assert.ok(Math.abs(body.y + 122 * (1 - idle.bottom) - 900) < 0.001);
    assert.ok(Math.abs(body.floorY - body.y) < 0.001);
    assert.ok(Math.abs(body.x - (side === 'left' ? body.wallLeft : body.wallRight)) < 0.001);
    const placed = r.container.getBoundingClientRect();
    assert.ok(Math.abs(placed.y + 122 * (1 - idle.bottom) - 900) <= 0.5);
    const visibleSide = side === 'left' ? placed.x + 122 * idle.left : placed.x + 122 * (1 - idle.right);
    assert.ok(Math.abs(visibleSide - (side === 'left' ? 0 : 1200)) <= 0.5);

    const slideStartedAt = vm.runInContext('performance.now()', r.context);
    Object.assign(body, { vx: 100, vy: 0, grounded: true });
    Object.assign(state, { phase: 'settled', lastTickAt: slideStartedAt });
    r.context._beginNekoIdleCat1PlaygroundCollisionDeformation(
      r.button, body, 'down', 600, slideStartedAt
    );
    r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, slideStartedAt);
    for (let i = 0; i < 11; i++) r.frame();
    assert.equal(
      r.button.classList.contains('is-neko-collision-deforming'),
      false,
      'resting support while sliding must not restart floor deformation'
    );
    r.settle();
    assert.deepEqual(r.resources(), { frames: 0, observers: 0, subscribers: 0 });
  }
});

async function installIdleClock(r) {
  const intervals = new Map();
  const { window, context } = r;
  Object.assign(context.document, {
    body: { classList: new Classes() }, readyState: 'complete',
    addEventListener() {}, getElementById: id => id === 'resetSessionButton' ? {} : null,
    querySelector: () => null,
    querySelectorAll: selector => selector === '.neko-idle-return-btn' ? [r.button] : [],
  });
  context.WebSocket = { OPEN: 1 };
  r.socketMessages = []; r.tierChanges = [];
  Object.assign(window, {
    location: { pathname: '/' }, localStorage: { getItem: () => null },
    appConst: {}, appState: { socket: { readyState: 1, send: message => r.socketMessages.push(message) } },
    live2dManager: { _goodbyeClicked: true },
    setInterval(fn) { intervals.set(intervals.size + 1, fn); return intervals.size; },
    clearInterval(id) { intervals.delete(id); },
  });
  window.addEventListener('neko:auto-goodbye:state-change', event => {
    if (event.detail.type !== 'visual-tier') return;
    r.tierChanges.push(event.detail);
    r.button.setAttribute('data-neko-idle-tier', event.detail.tier);
  });
  vm.runInContext(fs.readFileSync(path.join(root, 'static/app/app-auto-goodbye.js'), 'utf8'), context);
  await Promise.resolve(); await Promise.resolve();
  r.idleTick = () => [...intervals.values()].forEach(fn => fn());
  r.idleState = () => window.nekoAutoGoodbye.getState();
  r.idleTick();
}

test('gravity does not pause or reset the real idle clock', async () => {
  const r = runtime(); await installIdleClock(r);
  const napAt = r.idleState().thresholdsMs.cat2;
  r.advance(napAt - 1000); r.idleTick();
  assert.equal(r.idleState().visualTier, 'cat1');
  r.sample();
  assert.ok(!r.window.nekoAutoGoodbye.getIdleBlockReasons().includes('window-gravity-motion'));
  r.advance(6 * 60 * 1000); r.idleTick();
  assert.notEqual(r.idleState().visualTier, 'cat1', 'gravity must not freeze idle progression');
  r.settle(); r.idleTick();
  assert.equal(r.window.NekoDesktopWindowGravity.isMoving(), false);
  assert.ok(!r.window.nekoAutoGoodbye.getIdleBlockReasons().includes('window-gravity-motion'));
});

test('another bounce does not restart the idle countdown', async () => {
  const r = runtime(); await installIdleClock(r);
  const awakeInterval = r.idleState().thresholdsMs.cat2 - r.idleState().thresholdsMs.cat1;
  r.sample(); r.settle();
  for (let i = 0; i < 2; i++) {
    r.advance(awakeInterval - 1000); r.idleTick();
    assert.equal(r.idleState().visualTier, 'cat1');
    const tierBeforeBounce = r.idleState().visualTier;
    const interactionBeforeBounce = r.idleState().lastInteractionAt;
    r.sample({ x: 200, y: 100 - i * 30, width: 600, height: 650 }); r.advance(100);
    r.sample({ x: 200, y: 70 - i * 30, width: 600, height: 650 });
    assert.ok(!r.window.nekoAutoGoodbye.getIdleBlockReasons().includes('window-gravity-motion'));
    assert.equal(r.idleState().visualTier, tierBeforeBounce, 'window bounce must not change the idle tier');
    r.settle();
    assert.equal(r.idleState().visualTier, tierBeforeBounce, 'landing must not change the idle tier');
    assert.equal(r.idleState().lastInteractionAt, interactionBeforeBounce, 'bounce must not reset the idle clock');
    r.idleTick();
  }
});

test('sleeping cats keep their idle tier when a window moves', async () => {
  for (const tier of ['cat2', 'cat3']) for (const secondary of [false, true]) {
    const r = runtime(); await installIdleClock(r);
    const owner = sceneWindow(1, { x: 0, y: 0, width: 1200, height: 900 });
    const panel = { ...sceneWindow(2, { x: 200, y: 450, width: 600, height: 120 }, 'app'), collisionOnly: true };
    const sample = raised => secondary
      ? r.sample(owner.rect, { windows: [{ ...panel, rect: { ...panel.rect, y: raised ? 370 : 450 } }, owner] })
      : r.sample({ x: 200, y: raised ? 20 : 100, width: 600, height: 650 });
    sample(false); r.settle();
    const elapsed = r.context.Date.now() - r.idleState().lastInteractionAt;
    r.advance(r.idleState().thresholdsMs[tier] + 1000 - elapsed); r.idleTick();
    const restingTier = r.idleState().visualTier;
    assert.equal(restingTier, tier, 'the fixture must reach the requested sleeping tier');
    sample(false); r.advance(100); sample(true);
    assert.equal(r.idleState().visualTier, restingTier, 'window motion must preserve the sleeping tier');
    r.settle();
    assert.equal(r.idleState().visualTier, restingTier, 'landing must preserve the sleeping tier');
    r.idleTick();
    assert.equal(r.idleState().visualTier, restingTier, 'idle tick after landing must preserve the sleeping tier');
    assert.notEqual(r.idleState().lastTierSource, 'window-gravity-wake');
  }
});

test('drag and lifecycle cleanup do not create an idle-clock suppression', async () => {
  for (const end of ['press', 'cancel', 'remove', 'ball', 'return', 'pagehide']) {
    const r = runtime(); await installIdleClock(r);
    r.advance(10000); r.sample(); r.frame(); r.advance(20000);
    if (end === 'press') r.drag('return-ball-drag-start');
    if (end === 'cancel') r.window.NekoDesktopWindowGravity.cancel();
    if (end === 'remove') r.remove();
    if (end === 'ball') { r.setAppearance('ball'); r.emit('neko:auto-goodbye:state-change'); }
    if (end === 'return') r.emit('neko:cat-return-commit');
    if (end === 'pagehide') r.emit('pagehide');
    assert.ok(!r.window.NekoDesktopWindowGravity?.isMoving(), end);
    assert.ok(!r.window.nekoAutoGoodbye.getIdleBlockReasons().includes('window-gravity-motion'), end);
    const baseline = r.idleState().lastInteractionAt;
    assert.ok(r.context.Date.now() - baseline >= 30000, `${end}: gravity must not hide elapsed idle time`);
    r.advance(5000); r.idleTick();
    assert.equal(r.idleState().lastInteractionAt, baseline, `${end}: no stuck suppression or double accounting`);
  }
});

test('late idle-controller initialization keeps normal idle progression', async () => {
  const r = runtime(); r.sample(); r.frame();
  await installIdleClock(r);
  r.advance(20 * 60 * 1000); r.idleTick();
  assert.notEqual(r.idleState().visualTier, 'cat1');
  r.settle(); r.idleTick();
  assert.ok(!r.window.nekoAutoGoodbye.getIdleBlockReasons().includes('window-gravity-motion'));
});

test('dropping inside a pinned app ejects the cat and unpinning restores normal containment', () => {
  const r = runtime();
  const panel = { ...sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 }, 'app'), collisionOnly: true };
  r.rawSample(panel.rect, { windows: [panel] });
  assert.equal(r.state().phase, 'idle');
  prepareThrow(r, 40, 40);
  releaseThrow(r);
  const ejected = r.state();
  assert.equal(ejected.windowKey, '');
  assert.ok(ejected.x + 122 * (1 - 118 / 512) <= panel.rect.x);
  assert.ok(ejected.vx < -500 && ejected.vy < 0, 'the impulse points away from the center, against the throw');
  r.frame();
  assert.ok(r.state().x < ejected.x, 'the ejection continues beyond the window edge');

  prepareThrow(r);
  r.rawSample(panel.rect, { windows: [{ ...panel, collisionOnly: false }] });
  releaseThrow(r);
  assert.equal(r.state().windowKey, panel.key);
  assert.equal(r.state().x, 350);
  assert.equal(r.state().y, 300);
  r.frame();
  contained(r.state());
});

test('overlapping pinned app windows eject a desktop cat beyond both painted regions', () => {
  const r = runtime({ screenX: 1200, screenY: -100 });
  const body = attachPlaygroundBody(r, { width: 122, height: 122, x: 540, y: 255, grounded: true });
  const front = { ...sceneWindow(1, { x: 1560, y: 100, width: 300, height: 220 }, 'app'), collisionOnly: true };
  const back = { ...sceneWindow(2, { x: 1800, y: 100, width: 230, height: 220 }, 'app'), collisionOnly: true };
  r.rawSample(front.rect, { windows: [front, back] });
  assert.equal(r.state().phase, 'idle');
  assert.ok(body.x + 122 * 89 / 512 >= 830, 'the visible hull clears the rear obstacle as well');
  assert.ok(body.vx > 500);
  assert.equal(body.grounded, false);
  const position = { x: body.x, y: body.y, vx: body.vx, vy: body.vy };
  r.rawSample(front.rect, { windows: [front, back] });
  for (const key of Object.keys(position)) assert.equal(body[key], position[key], key);
});

test('crossing pinned windows eject the cat through an open corner', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, {
    x: 580, y: 420, width: 40, height: 40, grounded: true,
    visibleInsetRatios: { left: 0, right: 0, top: 0, bottom: 0 },
  });
  const vertical = { ...sceneWindow(1, { x: 500, y: 0, width: 200, height: 900 }, 'app'), collisionOnly: true };
  const horizontal = { ...sceneWindow(2, { x: 0, y: 380, width: 1200, height: 120 }, 'app'), collisionOnly: true };
  r.rawSample(vertical.rect, { windows: [vertical, horizontal] });
  assert.ok(body.x + body.width <= 500 || body.x >= 700);
  assert.ok(body.y + body.height <= 380 || body.y >= 500);
  assert.ok(body.vx && body.vy, 'the cat leaves diagonally when all four straight exits are covered');
});

test('a pinned window that covers a held cat uses an on-screen exit on release', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, { width: 122, height: 122, dragging: true });
  const panel = { ...sceneWindow(1, { x: 0, y: 100, width: 780, height: 620 }, 'app'), collisionOnly: true };
  r.rawSample(panel.rect, { windows: [panel] });
  assert.equal(body.x, 300);
  assert.equal(body.y, 200);
  body.dragging = false;
  r.window.NekoDesktopWindowGravity.releaseBody(r.button, body, { admit: false });
  assert.ok(body.x + 122 * 89 / 512 >= panel.rect.width, 'the cat escapes right when the radial exit is off-screen');
  assert.ok(body.vx > 500);
});

test('pinned app borders still support and bounce cats whose gravity belongs to an ordinary window', () => {
  const r = runtime();
  const outer = sceneWindow(2, { x: 0, y: 0, width: 1200, height: 900 });
  const panel = { ...sceneWindow(1, { x: 200, y: 450, width: 600, height: 120 }, 'app'), collisionOnly: true };
  r.sample(outer.rect, { windows: [panel, outer] });
  r.settle();
  assert.equal(r.state().windowKey, outer.key);
  assert.ok(Math.abs(r.state().y + 122 * (1 - 19 / 512) - panel.rect.y) < 0.01);
  r.advance(100);
  r.sample(outer.rect, { windows: [{ ...panel, rect: { ...panel.rect, y: 370 } }, outer] });
  assert.ok(r.state().vy < 0, 'a pinned border still transfers its movement on impact');
});

test('pinned app edges constrain desktop walks in all four directions without starting gravity', () => {
  const panel = { ...sceneWindow(1, { x: 400, y: 300, width: 200, height: 200 }, 'app'), collisionOnly: true };
  for (const [start, target, axis, expected] of [
    [{ x: 200, y: 330 }, { left: 700, top: 330 }, 'left', 400 - 122 * (1 - 118 / 512)],
    [{ x: 700, y: 330 }, { left: 200, top: 330 }, 'left', 600 - 122 * 89 / 512],
    [{ x: 430, y: 100 }, { left: 430, top: 600 }, 'top', 300 - 122 * (1 - 19 / 512)],
    [{ x: 430, y: 600 }, { left: 430, top: 100 }, 'top', 500 - 122 * 49 / 512],
  ]) {
    const r = runtime(start);
    r.gate.action = true; // Keep unrelated edge-peek presentation out of this walk test.
    r.sample(panel.rect, { windows: [panel] });
    const physics = r.window.NekoDesktopWindowGravity;
    const constrained = physics.constrainTarget(r.container, target);
    assert.ok(Math.abs(constrained[axis] - expected) < 0.01);
    assert.equal(physics.applyPosition(r.container, target.left, target.top), true);
    assert.ok(Math.abs(parseFloat(r.container.style[axis]) - expected) < 0.01);
    assert.equal(r.state().phase, 'idle');
    assert.equal(physics.canWalk(r.button), true);
    assert.equal(r.button.classList.contains('is-desktop-window-gravity'), false);
    assert.equal(r.resources().frames, 0);
    r.container.setAttribute('data-dragging', 'true');
    assert.equal(physics.applyPosition(r.container, target.left, target.top), false, 'manual dragging retains control');
    r.container.removeAttribute('data-dragging');
    r.sample(panel.rect, { windows: [] });
    assert.equal(physics.applyPosition(r.container, target.left, target.top), false, 'closed obstacles immediately stop blocking walks');
  }
});

test('pinning an existing gravity container ejects the cat into ordinary background physics', () => {
  const r = runtime();
  const owner = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 }, 'app');
  const outer = sceneWindow(2, { x: 0, y: 0, width: 1200, height: 900 });
  r.sample(owner.rect, { windows: [owner, outer] });
  assert.equal(r.state().windowKey, owner.key);
  prepareThrow(r); releaseThrow(r);
  const pinned = { ...owner, collisionOnly: true };
  r.sample(owner.rect, { windows: [pinned, outer] });
  const ejected = r.state();
  assert.equal(ejected.windowKey, outer.key);
  assert.ok(ejected.x + 122 * (1 - 118 / 512) <= pinned.rect.x);
  assert.ok(ejected.vx < -500 && ejected.vy < 0);
  r.sample(owner.rect, { windows: [pinned] });
  assert.equal(r.state().windowKey, '', 'losing the background must not adopt the pinned panel');
  for (const key of ['x', 'y', 'vx', 'vy']) assert.equal(r.state()[key], ejected[key], key);
});

test('a new pinned window can eject a cat beyond its fully covered gravity container', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, { width: 122, height: 122 });
  const owner = sceneWindow(2, { x: 250, y: 130, width: 250, height: 240 });
  const panel = { ...sceneWindow(1, { x: 120, y: 70, width: 650, height: 400 }, 'app'), collisionOnly: true };
  r.sample(owner.rect, { windows: [owner] });
  assert.equal(r.state().windowKey, owner.key);
  r.rawSample(owner.rect, { windows: [panel, owner] });
  assert.equal(r.state().windowKey, '');
  assert.ok(body.x + 122 * (1 - 118 / 512) <= panel.rect.x);
  assert.ok(body.vx < -500);
  r.frame();
  assert.equal(r.state().windowKey, '');
});

test('a fullscreen pinned window keeps the cat on-screen until shrinking opens an exit', () => {
  const r = runtime();
  const desktop = { x: 0, y: 0, width: 1200, height: 900 };
  const owner = sceneWindow(2, desktop);
  const panel = { ...sceneWindow(1, desktop, 'app'), collisionOnly: true };
  r.sample(desktop, { windows: [owner] });
  r.rawSample(desktop, { windows: [panel, owner] });
  const covered = r.state();
  assert.equal(covered.windowKey, owner.key);
  assert.equal(covered.x, 300);
  assert.equal(covered.y, 200);
  r.frame();
  contained(r.state());
  assert.ok(r.state().y > covered.y && r.state().vy > 0);

  const restored = { ...panel, rect: { x: 240, y: 100, width: 600, height: 650 } };
  r.rawSample(desktop, { windows: [restored, owner] });
  const ejected = r.state();
  contained(ejected);
  assert.ok(ejected.x + 122 * (1 - 118 / 512) <= restored.rect.x ||
            ejected.y + 122 * (1 - 19 / 512) <= restored.rect.y);
  assert.ok(ejected.vx < 0 && ejected.vy < 0);
});

test('a non-foreground window owns gravity across focus changes and independently moves its floor', () => {
  const r = runtime();
  const front = sceneWindow(1, { x: 850, y: 100, width: 300, height: 500 });
  const back = sceneWindow(2, { x: 200, y: 100, width: 600, height: 650 });
  r.sample(front.rect, { windows: [front, back] });
  assert.equal(r.state().windowKey, back.key);
  r.frame(32);
  const vy = r.state().vy;
  r.sample(back.rect, { windows: [back, front], status: 'changed', changes: ['identity'] });
  assert.equal(r.state().windowKey, back.key);
  assert.equal(r.state().vy, vy);
  r.settle(); r.sample(back.rect, { windows: [front, back] }); r.advance(100);
  const raised = { ...back, rect: { ...back.rect, y: 20 } };
  r.sample(front.rect, { windows: [front, raised] });
  assert.ok(r.state().vy < -400);
  contained(r.state());
});

test('raising the covered window takes a cat that sits in both', () => {
  const r = runtime();
  const covered = sceneWindow(1, { x: 180, y: 140, width: 640, height: 640 });
  const front = sceneWindow(2, { x: 160, y: 80, width: 680, height: 560 });
  r.sample(front.rect, { windows: [front, covered] });
  r.settle();
  assert.equal(r.state().phase, 'resting');
  assert.equal(r.state().windowKey, front.key);
  const before = r.state();
  r.sample(covered.rect, { windows: [covered, front] });
  assert.equal(r.state().windowKey, covered.key, 'the raised window becomes the container');
  assert.equal(r.state().x, before.x);
  assert.equal(r.state().vx, before.vx);
  assert.ok(r.state().y >= before.y, 'the cat stays on the raised floor or falls inside it');
  r.sample(front.rect, { windows: [front, covered] });
  assert.equal(r.state().windowKey, front.key, 'raising the other window takes the cat back');
});

test('a window raised during a stationary press becomes the owner on release', () => {
  const r = runtime();
  const covered = sceneWindow(1, { x: 180, y: 140, width: 640, height: 640 });
  const front = sceneWindow(2, { x: 160, y: 80, width: 680, height: 560 });
  r.sample(front.rect, { windows: [front, covered] });
  r.settle();
  assert.equal(r.state().windowKey, front.key);
  r.drag('return-ball-drag-start');
  r.sample(covered.rect, { windows: [covered, front] });
  assert.equal(r.state().windowKey, front.key, 'a held cat keeps the window it was resting on');
  r.drag('return-ball-drag-end');
  assert.equal(r.state().windowKey, covered.key, 'release adopts the window raised during the press');
  contained(r.state());
});

test('a solid pinned window still catches a falling cat when the scene lists its container first', () => {
  const r = runtime();
  const outer = sceneWindow(1, { x: 0, y: 0, width: 1200, height: 900 });
  const panel = { ...sceneWindow(2, { x: 100, y: 450, width: 522, height: 120 }, 'app'), collisionOnly: true };
  // Align the centers so an ejection would repeat vertically without drifting off the side.
  const body = attachPlaygroundBody(r, { width: 122, height: 122,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 } });
  r.sample(outer.rect, { windows: [outer, panel] });
  r.settle();
  assert.equal(r.state().windowKey, outer.key);
  assert.equal(r.state().phase, 'resting');
  assert.equal(r.state().y + body.height, panel.rect.y);
});

test('visible foreground borders act as platforms, while occluded borders cannot catch a cat', () => {
  const outer = sceneWindow(1, { x: 0, y: 0, width: 1200, height: 900 });
  const platform = sceneWindow(2, { x: 200, y: 450, width: 600, height: 120 });
  const front = runtime(), covered = runtime();
  front.sample(outer.rect, { windows: [platform, outer] });
  covered.sample(outer.rect, { windows: [outer, platform] });
  front.settle(); covered.settle();
  assert.equal(front.state().phase, 'resting');
  assert.ok(front.state().y > 330 && front.state().y < 334);
  assert.equal(covered.state().y, covered.state().bounds.bottom);
  front.sample(outer.rect, { windows: [platform, outer] }); front.advance(100);
  front.sample(outer.rect, { windows: [{ ...platform, rect: { ...platform.rect, y: 370 } }, outer] });
  assert.ok(front.state().vy < -400, 'a moving secondary border launches a resting cat');
});

test('swept side collisions catch large action moves and a fast moving secondary window', () => {
  const outer = sceneWindow(1, { x: 0, y: 0, width: 1200, height: 900 });
  const obstacle = sceneWindow(2, { x: 400, y: 100, width: 180, height: 800 });
  const r = runtime({ x: 800 }); r.sample(outer.rect, { windows: [obstacle, outer] });
  r.settle();
  r.window.NekoDesktopWindowGravity.applyPosition(r.container, 200, 200);
  assert.ok(r.state().x > 550 && r.state().x < 560, 'the body stops at the right border');
  const target = r.window.NekoDesktopWindowGravity.constrainTarget(r.container, { left: 100, top: r.state().y });
  assert.ok(target.distance < 0.01, 'walking must finish at a blocking border');
  const moving = runtime({ x: 800 }); moving.sample(outer.rect, { windows: [obstacle, outer] });
  moving.advance(16);
  moving.sample(outer.rect, { windows: [{ ...obstacle, rect: { ...obstacle.rect, x: 1050 } }, outer] });
  assert.ok(moving.state().x > 1020, 'a moving border cannot jump through the cat');
  assert.ok(moving.state().vx > 0);
});

function installPlaygroundSetting(r) {
  const storage = new Map();
  const entries = [];
  const releases = [];
  r.window.localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
  };
  r.context._forEachNekoIdleReturnButton = callback => callback(r.button);
  vm.runInContext(fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8'), r.context);
  const startAfterYarnTargetReady = r.context._startNekoIdleCat1PlaygroundDropAfterYarnTargetReady;
  // Keep the real setting, visibility guard, entry event and entry handler.
  // The downstream lifecycle has separate physics tests.
  r.context._startNekoIdleCat1PlaygroundDropAfterYarnTargetReady = (button, detail) => {
    entries.push({ button, detail });
    return true;
  };
  r.context._releaseAllNekoIdleCat1PlaygroundDropLifecycles = reason => releases.push(reason);
  return { entries, releases, api: r.window.nekoIdleCat1Playground, startAfterYarnTargetReady };
}

test('manual gravity setting immediately enters visible CAT1 through the existing Playground entry', () => {
  const r = runtime();
  const { api, entries, releases } = installPlaygroundSetting(r);
  assert.equal(api.isGravityCatEnabled(), false);
  api.setGravityCatEnabled(true);
  assert.equal(api.isGravityCatEnabled(), true);
  assert.equal(entries.length, 1, 'manual clicks must work before any active/tier event is cached');
  assert.equal(entries[0].button, r.button);
  assert.equal(entries[0].detail.source, 'gravity-cat-setting');
  api.setGravityCatEnabled(false);
  assert.equal(api.isGravityCatEnabled(), false);
  assert.deepEqual(releases, ['gravity-cat-disabled']);
});

test('cat visits keep local Playground gravity but register only the local cat body', () => {
  const r = runtime();
  installPlaygroundSetting(r);
  const starts = [];
  r.window.nekoVisitCatScene = { isActive: () => true };
  r.context._clearNekoIdleCat1QuestionMark = () => {};
  r.context._clearNekoIdleCat1PlaygroundQuestionBlockClone = () => {};
  r.context._startNekoIdleCat1PlaygroundDrop = (button, detail, options) => {
    starts.push({ button, detail, options });
    return true;
  };
  r.emit('neko:idle-cat1-playground-entry-request', {
    source: 'gravity-cat-setting', trigger: 'gravity-cat-setting',
  });
  assert.equal(starts.length, 1);
  assert.equal(starts[0].button, r.button);
  assert.equal(starts[0].options.catOnly, true);

  // Run the registration itself: catOnly keeps the cat body and skips the chat yarn.
  const dropState = { active: true, released: false, bodies: new Map(), entryQuestionBlockElement: null };
  r.button.__nekoIdleCat1PlaygroundDropState = dropState;
  [
    '_NEKO_IDLE_CAT1_PLAYGROUND_CAT_BODY_MASS', '_NEKO_IDLE_CAT1_PLAYGROUND_CAT_VISIBLE_INSET_RATIOS',
    '_NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS', '_NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS',
    '_NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ',
  ].forEach((name) => { if (!(name in r.context)) r.context[name] = 1; });
  r.context._NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS = {};
  r.context._getNekoIdleCat1PlaygroundDropState = () => dropState;
  r.context._getNekoIdleReturnContainerFromButton = () => r.container;
  const bodyOptions = new Map();
  r.context._createNekoIdleCat1PlaygroundPhysicsBody = (_kind, _element, options) => {
    bodyOptions.set(options.id, options);
    return { id: options.id };
  };
  r.context._captureNekoIdleCat1PlaygroundStartPositions = () => ({});
  r.context._getNekoIdleCat1PairMoveChatTarget = () => ({ mode: 'dom', shell: {}, rect: {} });
  r.context._clearNekoIdleCat1PlaygroundPointerListeners = () => {};
  r.context._installNekoIdleCat1PlaygroundPointerListeners = () => {};
  r.context._startNekoIdleCat1PlaygroundPhysics = () => {};
  const register = r.context._registerNekoIdleCat1PlaygroundPhysicsBodies;
  assert.equal(register(r.button, { catOnly: true }), true);
  assert.deepEqual(Array.from(dropState.bodies.keys()), ['cat']);
  register(r.button, {});
  assert.equal(dropState.bodies.has('yarn'), true);
  assert.equal(bodyOptions.get('yarn').collisionDeformationProfile.strength, 0.5);
  assert.equal(bodyOptions.get('yarn').collisionDeformationElement,
    bodyOptions.get('yarn').rotationElement,
    'yarn deformation stays on the visual layer instead of resizing its positioning host');
});

test('cat visit entry removes solo objects without resetting the running cat', () => {
  const r = runtime();
  const { api } = installPlaygroundSetting(r);
  const removed = [];
  const parent = { removeChild(element) { removed.push(element.id); } };
  const cat = { id: 'cat', x: 321, y: 234, vx: 145, vy: -87, dragging: false };
  const yarn = { id: 'yarn', element: { id: 'yarn' } };
  const desktopYarn = { id: 'desktop-yarn', desktop: true, element: { id: 'desktop-yarn', parentNode: parent } };
  const question = { id: 'question-block', element: { id: 'question-block', parentNode: parent } };
  question.visualCleanup = () => parent.removeChild(question.element);
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, bodies: new Map([
      ['cat', cat], ['yarn', yarn], ['desktop-yarn', desktopYarn], ['question-block', question],
    ]),
    container: r.container, pointerBodyId: '', targetMode: 'desktop',
    targetElement: desktopYarn.element, targetScreenRect: {}, entryQuestionBlockElement: question.element,
  };
  let stopped = 0, rebound = 0, restarted = 0;
  const lifecycle = [];
  r.window.addEventListener('neko:idle-cat1-playground-state', event => lifecycle.push(event.detail));
  r.context._stopNekoIdleCat1PlaygroundPhysics = () => { stopped++; };
  r.context._clearNekoIdleCat1PlaygroundPointerListeners = () => {};
  r.context._installNekoIdleCat1PlaygroundPointerListeners = () => { rebound++; };
  r.context._startNekoIdleCat1PlaygroundPhysics = () => { restarted++; };
  r.context._clearNekoIdleCat1QuestionMark = () => {};
  r.context._clearNekoIdleCat1PlaygroundQuestionBlockClone = () => {};
  r.context._releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold = () => false;

  assert.equal(api.enterVisitMode(), true);
  assert.deepEqual(Array.from(state.bodies.keys()), ['cat']);
  assert.equal(state.bodies.get('cat'), cat);
  assert.deepEqual({ x: cat.x, y: cat.y, vx: cat.vx, vy: cat.vy }, { x: 321, y: 234, vx: 145, vy: -87 });
  assert.deepEqual(removed.sort(), ['desktop-yarn', 'question-block']);
  assert.equal(state.targetMode, 'none');
  assert.equal(state.targetElement, null);
  assert.equal(state.targetScreenRect, null);
  assert.equal(state.entryQuestionBlockElement, null);
  assert.deepEqual({ stopped, rebound, restarted }, { stopped: 1, rebound: 1, restarted: 1 });
  assert.equal(lifecycle.at(-1).active, true);
  assert.equal(lifecycle.at(-1).yarnEnabled, false,
    'switching an existing session to Visit mode republishes the yarn-disabled state');
});

test('cat visit entry cancels a pending solo target and starts cat-only immediately', () => {
  const r = runtime();
  const { api, startAfterYarnTargetReady } = installPlaygroundSetting(r);
  const detail = { source: 'solo-playground', trigger: 'question-mark-entry' };
  const starts = [];
  const lifecycle = [];
  r.window.addEventListener('neko:idle-cat1-playground-state', event => lifecycle.push(event.detail));
  r.context._getNekoIdleCat1PairMoveChatTarget = () => null;
  r.context._requestNekoIdleCat1PlaygroundYarnTarget = () => true;
  r.context._clearNekoIdleCat1QuestionMark = () => {};
  r.context._setNekoIdleCat1QuestionMarkKeyboardTarget = () => {};
  r.context._clearNekoIdleCat1PlaygroundQuestionBlockClone = () => {};
  assert.equal(startAfterYarnTargetReady(r.button, detail), true);
  assert.deepEqual({ ...r.button.__nekoIdleCat1PlaygroundPendingEntry.detail }, {
    ...detail, restoreChatOnExit: true,
  });
  r.context._startNekoIdleCat1PlaygroundDrop = (button, entryDetail, options) => {
    starts.push({ button, entryDetail, options });
    return true;
  };

  assert.equal(api.enterVisitMode(), true);
  assert.equal(r.button.__nekoIdleCat1PlaygroundPendingEntry, null);
  assert.equal(starts.length, 1);
  assert.equal(starts[0].button, r.button);
  assert.deepEqual({ ...starts[0].entryDetail }, { ...detail, restoreChatOnExit: true });
  assert.equal(starts[0].options.catOnly, true);
  assert.equal(lifecycle.some(event => event.active === false && event.restoreChatOnExit === true), false,
    'transferring pending entry to Visit must not roll back its chat minimization');
});

test('the real Playground starter forwards catOnly and preserves a repeated active session', () => {
  const r = runtime();
  installPlaygroundSetting(r);
  const registrations = [];
  r.context._registerNekoIdleCat1PlaygroundPhysicsBodies = (button, options) => {
    registrations.push({ button, options });
    return true;
  };
  r.context._acquireNekoIdleCat1PlaygroundDropLifecycle = () => ({});
  let presentationSyncs = 0;
  r.context._syncNekoIdleReturnCurrentArt = () => { presentationSyncs++; return false; };
  r.context._installNekoIdleCat1PlaygroundPointerListeners = () => {};
  r.context._refreshNekoIdleCat1PlaygroundViewportBottom = () => {};
  r.context._startNekoIdleCat1PlaygroundPhysics = () => {};
  const start = r.context._startNekoIdleCat1PlaygroundDrop;
  assert.equal(start(r.button, {}, { catOnly: true }), true);
  assert.equal(start(r.button, {}), true);
  assert.deepEqual(registrations.map((item) => item.options.catOnly), [true, false]);
  assert.equal(registrations[0].button, r.button);
  const body = { x: 400, y: 300, vx: 75, vy: -90, dragging: true };
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, token: 17, pointerId: 9, bodies: new Map([['cat', body]]),
  };
  r.button.setAttribute('data-neko-idle-tier', 'cat3');
  assert.equal(start(r.button, {}, { catOnly: true }), true,
    'an existing session is already entered even after its tier changes');
  assert.equal(registrations.length, 2, 'a repeated request cannot recreate the body');
  assert.equal(presentationSyncs, 2, 'a repeated request cannot reset presentation');
  assert.equal(r.button.__nekoIdleCat1PlaygroundDropState, state);
  assert.equal(state.bodies.get('cat'), body);
  assert.equal(state.token, 17);
  assert.equal(state.pointerId, 9);
  assert.deepEqual([body.x, body.y, body.vx, body.vy, body.dragging], [400, 300, 75, -90, true]);
});

test('release-all restores ordinary presentation only when requested for an active Playground session', () => {
  for (const active of [false, true]) for (const restorePresentation of [false, true]) {
    const r = runtime({ web: true });
    const { registry } = installSharedCatPresentation(r);
    const timers = installRealArtTransitionTimers(r);
    attachPlaygroundBody(r, { width: 122, height: 122, dragging: true });
    const state = r.button.__nekoIdleCat1PlaygroundDropState;
    state.active = active;
    state.released = !active;
    r.button.setAttribute('data-neko-idle-tier', 'cat3');
    const drag = registry.getAppearance('drag.cat3', { random: false }).url;
    const idle = registry.getAppearance('idle.cat3').url;
    r.art.src = drag;
    Object.assign(r.context, {
      _forEachNekoIdleReturnButton: callback => callback(r.button),
      _cancelNekoIdleCat1PlaygroundPendingEntry() {},
      _clearNekoIdleCat1PlaygroundQuestionBlockClone() {},
    });
    loadAvatarFunction(r, 'idle-playground.js', '_releaseAllNekoIdleCat1PlaygroundDropLifecycles');
    r.context._releaseAllNekoIdleCat1PlaygroundDropLifecycles('gravity-cat-disabled', { restorePresentation });
    assert.equal(state.active, false);
    if (active && restorePresentation) {
      assert.equal(r.art.__nekoIdleTransitionTo, idle);
      timers.get(r.art.__nekoIdleTransitionTimer)();
      assert.equal(r.art.src, idle);
    } else {
      assert.equal(r.art.src, drag, 'ordinary exit and inactive sessions must not start a restore transition');
      assert.equal(timers.size, 0);
    }
  }
});

test('gravity preference on an ordinary model waits for active CAT1 and ignores a late entry after OFF', () => {
  const r = runtime();
  const { api, entries } = installPlaygroundSetting(r);
  r.container.style.display = 'none';
  api.setGravityCatEnabled(true);
  assert.equal(entries.length, 0);
  r.container.style.display = 'block';
  r.emit('neko:cat-local-active-change', { active: true, appearance: 'cat', tier: 'cat1' });
  r.frame();
  assert.equal(entries.length, 1);
  assert.equal(entries[0].detail.source, 'gravity-cat-auto-entry');
  r.emit('neko:cat-local-active-change', { active: true, appearance: 'cat', tier: 'cat1' });
  api.setGravityCatEnabled(false);
  r.frame();
  assert.equal(entries.length, 1, 'queued activation must recheck the saved preference');
});

test('waking from sleep restores gravity after the tier attribute is written', () => {
  const r = runtime();
  const { api, entries } = installPlaygroundSetting(r);
  api.setGravityCatEnabled(true);
  assert.equal(entries.length, 1);
  r.button.setAttribute('data-neko-idle-tier', 'cat3');
  r.emit('neko:auto-goodbye:state-change', { type: 'visual-tier', tier: 'cat3' });
  r.frame();
  assert.equal(entries.length, 1, 'sleep must not start another drop');
  r.emit('neko:auto-goodbye:state-change', { type: 'visual-tier', tier: 'cat1' });
  r.button.setAttribute('data-neko-idle-tier', 'cat1');
  r.frame();
  assert.equal(entries.length, 2, 'waking must re-enter even without a cached active event');
  assert.equal(entries[1].detail.source, 'gravity-cat-auto-entry');
  api.setGravityCatEnabled(false);
  r.emit('neko:auto-goodbye:state-change', { type: 'visual-tier', tier: 'cat1' });
  r.frame();
  assert.equal(entries.length, 2, 'a wake queued after OFF must not enter');
});

test('CAT2/CAT3 and hidden CAT1 cannot be entered by the manual gravity setting', () => {
  for (const tier of ['cat2', 'cat3']) {
    const r = runtime();
    const { api, entries } = installPlaygroundSetting(r);
    r.button.setAttribute('data-neko-idle-tier', tier);
    api.setGravityCatEnabled(true);
    r.emit('neko:cat-local-active-change', { active: true, appearance: 'cat', tier });
    r.frame();
    assert.equal(entries.length, 0);
  }
  const r = runtime();
  const { api, entries } = installPlaygroundSetting(r);
  r.container.setAttribute('data-neko-return-visible', 'false');
  api.setGravityCatEnabled(true);
  assert.equal(entries.length, 0);
});

test('target constraints preserve vertical reachability and shared release sampling uses the 120ms window', () => {
  const r = runtime();
  r.sample({ x: 0, y: 0, width: 1200, height: 900 }, { windows: [sceneWindow(1, { x: 0, y: 0, width: 1200, height: 900 })] });
  r.frame();
  const state = r.state();
  const target = r.window.NekoDesktopWindowGravity.constrainTarget(r.container, {
    left: state.x,
    top: Math.max(state.bounds.top, state.y - 40),
  });
  assert.ok(target.top < state.y, 'vertical target movement must be retained');
  assert.ok(target.distance >= 39 && target.distance <= 41);

  r.advance(100);
  const sampler = r.window.NekoDesktopWindowGravity.createDragSampleSession();
  sampler.moved = true;
  r.window.NekoDesktopWindowGravity.recordDragSample(sampler, { screenX: 100, screenY: 200, timestamp: 1000 });
  r.window.NekoDesktopWindowGravity.recordDragSample(sampler, { screenX: 160, screenY: 230, timestamp: 1060 });
  const velocity = r.window.NekoDesktopWindowGravity.getReleaseVelocity(sampler, 1060, false);
  assert.equal(velocity.vx, 1000);
  assert.equal(velocity.vy, 500);
  assert.equal(r.window.NekoDesktopWindowGravity.getReleaseVelocity(sampler, 1200, false), null);
  assert.equal(r.window.NekoDesktopWindowGravity.getReleaseVelocity(sampler, 1060, true), null);
});

test('explicit empty scenes and transparent gaps between app surfaces never become a full-window gravity box', () => {
  const r = runtime();
  r.sample({ x: 0, y: 0, width: 1200, height: 900 }, { windows: [] });
  assert.equal(r.state().phase, 'idle');
  r.sample(undefined, { windows: [
    sceneWindow(1, { x: 0, y: 0, width: 200, height: 500 }, 'app'),
    sceneWindow(2, { x: 700, y: 0, width: 200, height: 500 }, 'app'),
  ] });
  assert.equal(r.state().phase, 'idle');
  r.sample(undefined, { windows: [sceneWindow(3, { x: 200, y: 100, width: 600, height: 650 }, 'app')] });
  r.frame(); assert.equal(r.state().phase, 'falling');
});

test('secondary left and underside borders bounce action motion and upward playground throws', () => {
  const outer = sceneWindow(1, { x: 0, y: 0, width: 1200, height: 900 });
  const wall = sceneWindow(2, { x: 400, y: 100, width: 180, height: 800 });
  const left = runtime({ x: 80 }); left.sample(outer.rect, { windows: [wall, outer] });
  left.settle();
  left.window.NekoDesktopWindowGravity.applyPosition(left.container, 800);
  assert.ok(left.state().x > 300 && left.state().x < 310);
  assert.ok(left.state().vx < 0);

  const r = runtime({ x: 350, y: 500 });
  const body = { id: 'cat', element: r.container, x: 350, y: 500, vx: 0, vy: -1100, grounded: false };
  r.button.__nekoIdleCat1PlaygroundDropState = { active: true, bodies: new Map([['cat', body]]) };
  r.sample(outer.rect, { windows: [sceneWindow(3, { x: 200, y: 300, width: 600, height: 120 }), outer] });
  for (let i = 0; i < 14 && r.state().vy < 0; i++) r.frame();
  assert.ok(r.state().vy > 0, 'the bottom border catches the upward throw');
  assert.ok(r.state().y >= 408);
});

test('playground can rest on a secondary border without losing support or restarting gravity', () => {
  const r = runtime();
  const body = { id: 'cat', element: r.container, x: 300, y: 200, vx: 0, vy: 0, grounded: false };
  r.button.__nekoIdleCat1PlaygroundDropState = { active: true, bodies: new Map([['cat', body]]) };
  r.sample(undefined, { windows: [
    sceneWindow(2, { x: 200, y: 450, width: 600, height: 120 }),
    sceneWindow(1, { x: 0, y: 0, width: 1200, height: 900 }),
  ] });
  r.settle();
  r.window.NekoDesktopWindowGravity.stepBody(r.button, body, r.context.performance.now());
  assert.equal(r.state().phase, 'resting');
  assert.equal(body.grounded, true);
  assert.ok(body.y < 334);
  assert.equal(r.resources().frames, 0);
  r.sample(undefined, { windows: [sceneWindow(1, { x: 0, y: 0, width: 1200, height: 900 })] });
  r.frame(); assert.ok(body.vy > 0, 'closing the supporting window resumes falling');
});

test('closing the containing window transfers motion to a background window without a reset', () => {
  const r = runtime();
  const owner = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 });
  const outer = sceneWindow(2, { x: 0, y: 0, width: 1200, height: 900 });
  r.sample(owner.rect, { windows: [owner, outer] });
  prepareThrow(r); releaseThrow(r);
  const before = r.state();
  r.sample(outer.rect, { windows: [outer], status: 'changed', changes: ['identity'] });
  const after = r.state();
  assert.equal(after.windowKey, outer.key);
  for (const key of ['x', 'y', 'vx', 'vy']) assert.equal(after[key], before[key], key);
  assert.equal(r.resources().frames, 1); assert.equal(r.resources().observers, 1);
  r.frame(); assert.ok(r.state().y < before.y && r.state().x > before.x);
});

test('closed owner and secondary borders disappear before integrating the pending frame', () => {
  for (const closeOwner of [true, false]) {
    const r = runtime(), control = runtime();
    const outer = sceneWindow(2, { x: 0, y: 0, width: 1200, height: 900 });
    const removed = sceneWindow(1, closeOwner
      ? { x: 200, y: 100, width: 600, height: 350 }
      : { x: 200, y: 450, width: 600, height: 120 });
    r.sample(outer.rect, { windows: [removed, outer] });
    control.sample(outer.rect, { windows: [outer] });
    for (const runtime of [r, control]) { prepareThrow(runtime, 10, 40); releaseThrow(runtime); }
    r.advance(50); r.sample(outer.rect, { windows: [outer] }); control.frame(50);
    assert.ok(r.state().vy > 1000, 'a closed border must not produce a final ghost rebound');
    for (const key of ['x', 'y', 'vx', 'vy']) assert.ok(Math.abs(r.state()[key] - control.state()[key]) < 0.001, key);
    // A RAF whose timestamp precedes the native close notification cannot step twice.
    const before = r.state(); r.frame(-2); assert.equal(r.state().y, before.y);
  }
});

test('closing the last window preserves the throw and finishes once at the desktop floor', () => {
  for (const empty of [
    { status: 'unavailable', reason: 'no-window' },
    { status: 'unavailable', reason: 'no-window-on-model-display' },
    { windows: [] },
  ]) {
    const r = runtime(); r.sample(); prepareThrow(r); releaseThrow(r);
    const before = r.state(); r.sample(undefined, empty);
    assert.equal(r.state().windowKey, '');
    for (const key of ['x', 'y', 'vx', 'vy']) assert.equal(r.state()[key], before[key], key);
    r.frame(); assert.ok(r.state().x > before.x && r.state().y < before.y);
    r.settle(); assert.equal(r.state().phase, 'idle');
    assert.ok(Math.abs(parseFloat(r.container.style.top) + 122 * (1 - 19 / 512) - 900) < 0.01);
    assert.equal(r.resources().frames, 0); assert.equal(r.resources().observers, 0);
    r.sample(undefined, empty); assert.equal(r.state().phase, 'idle', 'empty scenes do not restart gravity');
  }
});

test('no-window notifications never start gravity for a cat that was not inside a window', () => {
  const r = runtime();
  r.sample(undefined, { status: 'unavailable', reason: 'no-window' });
  assert.equal(r.state().phase, 'idle');
  assert.equal(r.resources().frames, 0);
});

test('an ongoing closure fall can bind a newly available window without losing velocity', () => {
  const r = runtime(); r.sample(); prepareThrow(r); releaseThrow(r);
  r.sample(undefined, { windows: [] }); r.frame();
  const before = r.state();
  const next = sceneWindow(3, { x: 0, y: 0, width: 1200, height: 900 });
  r.sample(next.rect, { windows: [next] });
  assert.equal(r.state().windowKey, next.key);
  for (const key of ['x', 'y', 'vx', 'vy']) assert.equal(r.state()[key], before[key], key);
  r.settle(); assert.equal(r.state().phase, 'resting');
});

test('a remaining window border supports a closure fall and closing it resumes the same fall', () => {
  const r = runtime();
  const owner = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 });
  const platform = sceneWindow(2, { x: 200, y: 500, width: 600, height: 120 });
  r.sample(owner.rect, { windows: [owner, platform] });
  r.sample(platform.rect, { windows: [platform] }); r.settle();
  assert.equal(r.state().windowKey, ''); assert.equal(r.state().phase, 'resting');
  const before = r.state(); assert.ok(Math.abs(before.y + 122 * (1 - 19 / 512) - 500) < 0.01);
  for (let i = 0; i < 20; i++) { r.advance(16); r.sample(platform.rect, { windows: [platform] }); }
  assert.equal(r.resources().frames, 0, 'unchanged scenes must not wake a resting continuation');
  r.sample(undefined, { status: 'unavailable', reason: 'no-window' });
  assert.equal(r.state().x, before.x); assert.equal(r.state().y, before.y);
  r.frame(); assert.ok(r.state().y > before.y); r.settle();
  assert.equal(r.state().phase, 'idle');
});

test('closing a window during a held press preserves the pointer and releases smoothly', () => {
  const r = runtime(); r.sample(); r.frame();
  r.drag('return-ball-drag-start');
  const before = r.state(), top = r.container.style.top;
  r.advance(200); r.sample(undefined, { status: 'unavailable', reason: 'no-window' });
  r.frame(500);
  assert.equal(r.state().pointerHeld, true); assert.equal(r.container.style.top, top);
  r.drag('return-ball-drag-end');
  assert.equal(r.state().vy, before.vy);
  r.frame(); assert.ok(r.state().y > before.y);
});

test('closing a moving box after impact preserves its rebound and deformation through the handoff', () => {
  const r = runtime();
  const owner = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 });
  const outer = sceneWindow(2, { x: 0, y: 0, width: 1200, height: 900 });
  r.sample(owner.rect, { windows: [owner, outer] }); r.settle();
  r.sample(owner.rect, { windows: [owner, outer] }); r.advance(100);
  const raised = { ...owner, rect: { ...owner.rect, y: 20 } };
  r.sample(raised.rect, { windows: [raised, outer] });
  const before = r.state(), squash = r.button.style.getPropertyValue('--neko-collision-scale-y');
  assert.ok(before.vy < -400); assert.ok(Number(squash) < 1);
  assert.equal(r.button.style.getPropertyValue('--neko-collision-origin-y'), `${(1 - 19 / 512) * 100}%`);
  r.sample(outer.rect, { windows: [outer] });
  assert.equal(r.state().vy, before.vy); assert.equal(r.state().y, before.y);
  assert.equal(r.button.style.getPropertyValue('--neko-collision-scale-y'), squash);
  r.frame(); assert.ok(r.state().y < before.y);
});

test('closure continuation preserves playground impulses and hands invalid sensing back to Playground', () => {
  const r = runtime();
  const body = { id: 'cat', element: r.container, x: 300, y: 200, vx: 250, vy: -200,
    grounded: false, dragging: false };
  r.button.__nekoIdleCat1PlaygroundDropState = { active: true, bodies: new Map([['cat', body]]) };
  r.sample(); r.sample(undefined, { status: 'unavailable', reason: 'no-window' });
  r.frame(16);
  const before = r.state();
  r.window.NekoDesktopWindowGravity.stepBody(r.button, body, r.context.performance.now());
  assert.equal(r.state().y, before.y); assert.equal(body.vy, -200 + 1440 * 0.016);
  r.sample(null);
  assert.equal(r.state().phase, 'idle');
  assert.equal(r.resources().frames, 1, 'the remaining frame belongs to the Playground fallback owner');
  assert.equal(r.resources().observers, 0);
});

test('a contained cat falls alongside actions and settles without owning the presentation lock or RAF work', () => {
  const r = runtime();
  r.sample();
  assert.equal(r.window.NekoDesktopWindowInteractions.getState().activeKind, '');
  let fell = false, rebounded = false;
  for (let i = 0; i < 800 && r.resources().frames; i++) {
    r.frame();
    const state = r.state();
    contained(state);
    fell ||= state.vy > 100;
    rebounded ||= state.vy < -100;
  }
  assert.ok(fell && rebounded);
  assert.equal(r.state().phase, 'resting');
  assert.equal(r.state().y, r.state().bounds.bottom);
  assert.equal(r.resources().frames, 0);
  for (let i = 0; i < 20; i++) { r.advance(200); r.sample(); }
  assert.equal(r.resources().frames, 0, 'stationary window heartbeats must not inject energy');
});

test('vertical window shaking launches the cat and loses energy after the window stops', () => {
  const r = runtime();
  r.sample(); r.settle(); r.sample(); r.advance(200);
  r.sample({ x: 200, y: 20, width: 600, height: 650 }, { status: 'changed', changes: ['position'] });
  assert.ok(r.state().vy < -400);
  const peaks = [];
  let previousVy = r.state().vy;
  for (let i = 0; i < 1000 && r.resources().frames; i++) {
    r.frame();
    const state = r.state(); contained(state);
    if (previousVy < 0 && state.vy >= 0) peaks.push(state.bounds.bottom - state.y);
    previousVy = state.vy;
  }
  assert.ok(peaks.length >= 2);
  assert.ok(peaks[1] < peaks[0] * 0.6, 'later rebounds must be visibly smaller');
  assert.equal(r.state().phase, 'resting');
  assert.equal(r.resources().frames, 0);
});

test('all four moving walls resolve inward with bounded speed, including large resize steps', () => {
  for (const [box, axis, sign] of [
    [{ x: 390, y: 100, width: 500, height: 650 }, 'vx', 1],
    [{ x: 200, y: 100, width: 120, height: 650 }, 'vx', -1],
    [{ x: 200, y: 300, width: 600, height: 500 }, 'vy', 1],
    [{ x: 200, y: 0, width: 600, height: 230 }, 'vy', -1],
  ]) {
    const r = runtime(); r.sample(); r.advance(200); r.sample(box);
    contained(r.state());
    assert.ok(r.state()[axis] * sign > 0, `${axis} points into the box`);
    for (let i = 0; i < 80; i++) { r.frame(); contained(r.state()); }
  }
});

test('floor friction carries horizontal motion and reversing windows do not tunnel through the cat', () => {
  const r = runtime(); r.sample(); r.settle();
  for (let i = 0; i < 12; i++) {
    r.advance(200);
    r.sample({ x: i % 2 ? 100 : 440, y: i % 2 ? 90 : 40, width: 600, height: 650 });
    contained(r.state());
    for (let j = 0; j < 8; j++) { r.frame(); contained(r.state()); }
  }
  r.settle();
  assert.equal(r.state().phase, 'resting');
});

test('old revisions and long sample gaps cannot fabricate a shake', () => {
  const r = runtime(); const old = r.sample(); r.settle(); r.advance(5000);
  const moved = r.sample({ x: 200, y: 20, width: 600, height: 650 });
  assert.equal(r.state().vy, 0);
  r.repeat(old);
  assert.equal(r.state().revision, moved.revision);
  r.repeat(moved);
  assert.equal(r.state().vy, 0);
  r.frame(60000); contained(r.state());
});

test('frame-rate window updates preserve falling time between native facts and RAF callbacks', () => {
  const still = runtime(); const moving = runtime();
  still.sample(); moving.sample();
  for (let i = 0; i < 30; i++) {
    still.frame(16);
    moving.advance(8);
    moving.sample({ x: 200 + i % 2, y: 100, width: 600, height: 650 });
    moving.frame(8);
  }
  assert.ok(Math.abs(still.state().y - moving.state().y) < 0.5);
  assert.ok(Math.abs(still.state().vy - moving.state().vy) < 0.5);
});

test('a native sample followed by an older RAF timestamp cannot double-integrate motion', () => {
  const r = runtime(); r.sample();
  r.advance(16); r.sample({ x: 201, y: 100, width: 600, height: 650 });
  const before = r.state();
  r.frame(-2);
  assert.equal(r.state().y, before.y);
  assert.equal(r.state().vy, before.vy);
  r.frame(18);
  const control = runtime(); control.sample(); control.frame(16); control.frame(16);
  assert.ok(Math.abs(r.state().y - control.state().y) < 0.5);
});

test('press freezes position, stationary release resumes, real drag releases ownership immediately', () => {
  const r = runtime(); r.sample(); r.frame();
  r.container.setAttribute('data-dragging', 'pending');
  r.drag('return-ball-drag-start');
  const before = r.container.style.top;
  r.frame(500);
  assert.equal(r.container.style.top, before);
  assert.equal(r.state().pointerHeld, true);
  r.container.removeAttribute('data-dragging');
  r.drag('return-ball-drag-end'); r.frame();
  assert.notEqual(r.container.style.top, before);
  r.drag('return-ball-drag-start');
  r.drag('return-ball-drag-active');
  assert.equal(r.state().phase, 'idle');
  assert.equal(r.resources().frames, 0);
  const deadline = r.window.NekoDesktopWindowInteractions.getState().cooldownUntil;
  r.container.style.left = '350px'; r.container.style.top = '200px';
  r.drag('return-ball-drag-end'); r.advance(200); r.sample();
  assert.equal(r.state().phase, 'falling', 'drop back inside resumes gravity immediately');
  assert.equal(r.window.NekoDesktopWindowInteractions.getState().cooldownUntil, deadline);
});

test('an existing edge presentation cooldown does not delay containment gravity', () => {
  const r = runtime();
  r.window.NekoDesktopWindowInteractions.completePresentation(30000);
  r.sample();
  assert.equal(r.state().phase, 'falling');
});

test('minimizing the window under a desktop cat releases the invisible floor', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, {
    x: 300, y: 278, vx: 0, vy: 0, grounded: true, floorY: 778,
    width: 122, height: 122,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
  });
  const support = sceneWindow(1, { x: 200, y: 400, width: 400, height: 200 });
  r.rawSample(support.rect, { windows: [support] });
  assert.equal(body.grounded, true, 'a window top can hold a desktop cat');
  assert.equal(r.state().phase, 'idle');
  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  assert.equal(body.grounded, false, 'losing that window must resume the fall');
  assert.equal(body.y, 278);
  assert.equal(r.state().phase, 'idle');
});

test('releasing a stationary press drops a desktop cat whose window vanished', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, {
    x: 300, y: 278, vx: 0, vy: 0, grounded: true, floorY: 778, dragging: true,
    width: 122, height: 122,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
  });
  const support = sceneWindow(1, { x: 200, y: 400, width: 400, height: 200 });
  r.rawSample(support.rect, { windows: [support] });
  r.rawSample(undefined, { status: 'unavailable', reason: 'read-failed' });
  assert.equal(body.grounded, true, 'a held cat keeps its pose until release');
  assert.equal(body.y, 278);
  body.dragging = false;
  r.window.NekoDesktopWindowGravity.releaseBody(r.button, body, { admit: false });
  assert.equal(body.grounded, false, 'release resumes the fall from the vanished edge');
  assert.equal(body.y, 278);
});

test('a busy sample during a stationary press keeps the desktop cat grounded', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, {
    x: 300, y: 278, vx: 0, vy: 0, grounded: true, floorY: 778, dragging: true,
    width: 122, height: 122,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
  });
  const support = sceneWindow(1, { x: 200, y: 400, width: 400, height: 200 });
  r.rawSample(support.rect, { windows: [support] });
  r.rawSample(undefined, { status: 'pending', reason: 'busy' });
  body.dragging = false;
  r.window.NekoDesktopWindowGravity.releaseBody(r.button, body, { admit: false });
  assert.equal(body.grounded, true);
  assert.equal(body.y, 278);
});

test('a window that returns before the press ends keeps the desktop cat grounded', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, {
    x: 300, y: 278, vx: 0, vy: 0, grounded: true, floorY: 778, dragging: true,
    width: 122, height: 122,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
  });
  const support = sceneWindow(1, { x: 200, y: 400, width: 400, height: 200 });
  r.rawSample(support.rect, { windows: [support] });
  r.rawSample(undefined, { status: 'unavailable', reason: 'read-failed' });
  r.rawSample(support.rect, { windows: [support] });
  body.dragging = false;
  r.window.NekoDesktopWindowGravity.releaseBody(r.button, body, { admit: false });
  assert.equal(body.grounded, true);
  assert.equal(body.y, 278);
});

test('an invalid sensing result releases a desktop cat resting on a window', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, {
    x: 300, y: 278, vx: 0, vy: 0, grounded: true, floorY: 778,
    width: 122, height: 122,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
  });
  const support = sceneWindow(1, { x: 200, y: 400, width: 400, height: 200 });
  r.rawSample(support.rect, { windows: [support] });
  assert.equal(body.grounded, true);
  assert.equal(r.state().phase, 'idle');
  r.rawSample(undefined, { status: 'unavailable', reason: 'read-failed' });
  assert.equal(body.grounded, false, 'a failed scene read must resume the fall');
  assert.equal(body.y, 278);
});

test('a cat already on the desktop floor stays grounded when every window disappears', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, {
    x: 300, y: 778, vx: 0, vy: 0, grounded: true, floorY: 778,
    width: 122, height: 122,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
  });
  const support = sceneWindow(1, { x: 200, y: 400, width: 400, height: 200 });
  r.rawSample(support.rect, { windows: [support] });
  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  assert.equal(body.grounded, true);
  assert.equal(body.y, 778);
});

test('a desktop cat slides into a window edge without entering it', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r, {
    x: 360, y: 778, vx: 400, vy: 0, grounded: true,
    width: 122, height: 122,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
  });
  const target = sceneWindow(1, { x: 500, y: 200, width: 300, height: 700 });
  r.rawSample(target.rect, { windows: [target] });
  assert.equal(r.state().phase, 'idle');
  body.x = 420;
  assert.equal(r.window.NekoDesktopWindowGravity.collideDesktopBody(
    r.button, body, 0.016, { x: 360, y: 778 },
  ), true);
  assert.equal(body.x, 378);
  assert.ok(body.vx < 0);
  assert.equal(r.state().phase, 'idle');
  assert.equal(r.state().windowKey, undefined);
});

test('a scene alone cannot admit an idle Playground cat into a window', () => {
  const r = runtime({ x: 300, y: 200 });
  const target = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 });
  const body = attachPlaygroundBody(r);

  r.rawSample(target.rect, { windows: [target] });
  assert.equal(r.state().phase, 'idle', 'scene arrival alone must not claim the body');
  r.window.NekoDesktopWindowGravity.releaseBody(r.button, body, { admit: false });
  assert.equal(r.state().phase, 'idle', 'an ordinary click release is not an admission');

  r.window.NekoDesktopWindowGravity.releaseBody(r.button, body, { admit: true });
  assert.equal(r.state().phase, 'falling');
  assert.equal(r.state().windowKey, target.key);
});

test('a release without a gravity scene does not freeze or replay after a legacy rect', () => {
  const r = runtime({ x: 300, y: 200 });
  const body = attachPlaygroundBody(r, { vx: 240, vy: -180 });
  const gravity = r.window.NekoDesktopWindowGravity;

  gravity.releaseBody(r.button, body, { admit: true });
  assert.equal(r.state().phase, 'idle');
  assert.equal(gravity.stepBody(r.button, body, r.context.performance.now()), false,
    'without an owner the Playground keeps its normal throw path');

  r.rawSample({ x: 200, y: 100, width: 600, height: 650 });
  assert.equal(r.state().phase, 'idle', 'legacy focused-window rects are not gravity scenes');
  r.rawSample(undefined, { windows: [sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 })] });
  assert.equal(r.state().phase, 'idle', 'a rejected release is not replayed by a later scene');

  gravity.releaseBody(r.button, body, { admit: true });
  assert.equal(r.state().phase, 'falling');
  assert.equal(r.state().vx, 240);
  assert.equal(r.state().vy, -180);
});

test('an empty scene consumes a completed release, but a later release inside can enter', () => {
  const r = runtime({ x: 20, y: 200 });
  const target = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 });
  const body = attachPlaygroundBody(r, { x: 20, y: 200, dragging: true });
  const gravity = r.window.NekoDesktopWindowGravity;

  r.drag('return-ball-drag-start');
  body.x = 300; body.y = 200;
  r.drag('return-ball-drag-motion');
  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  body.dragging = false;
  r.drag('return-ball-drag-end');

  r.rawSample(target.rect, { windows: [target] });
  assert.equal(gravity.getState().phase, 'idle',
    'a release made with no window must not be replayed by a later scene');

  body.dragging = true;
  r.drag('return-ball-drag-start');
  body.x = 300; body.y = 200;
  r.drag('return-ball-drag-motion');
  assert.equal(gravity.getState().phase, 'idle', 'dragging never admits a window');
  body.dragging = false;
  gravity.releaseBody(r.button, body, { admit: true });
  assert.equal(gravity.getState().windowKey, target.key,
    'the final release point can enter once a real scene exists');
});

test('a session that started with no window can admit a later release', () => {
  const r = runtime({ x: 20, y: 200 });
  const target = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 });
  const body = attachPlaygroundBody(r, { x: 20, y: 200, dragging: true });
  const gravity = r.window.NekoDesktopWindowGravity;

  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  assert.equal(gravity.getState().phase, 'idle');
  r.drag('return-ball-drag-start');
  body.x = 300; body.y = 200;
  r.drag('return-ball-drag-motion');
  r.rawSample(target.rect, { windows: [target] });
  assert.equal(gravity.getState().phase, 'idle');
  body.dragging = false;
  gravity.releaseBody(r.button, body, { admit: true });
  assert.equal(gravity.getState().windowKey, target.key);
});

test('manual dragging is free at every point; only the final release enters a window', () => {
  const r = runtime({ x: 20, y: 200 });
  const target = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 });
  const body = attachPlaygroundBody(r, { x: 20, y: 200, dragging: true });
  const gravity = r.window.NekoDesktopWindowGravity;
  r.container.style.left = '20px';
  r.rawSample(target.rect, { windows: [target] });

  body.x = 300; body.y = 200; r.container.style.left = '300px';
  assert.equal(gravity.dragBody(r.button, body), false);
  assert.equal(r.state().phase, 'idle', 'crossing into a window does not constrain the pointer');

  body.x = 20; body.y = 200; r.container.style.left = '20px';
  assert.equal(gravity.dragBody(r.button, body), false);
  assert.equal(r.state().phase, 'idle', 'crossing back out is equally free');

  body.dragging = false; body.vx = 900; body.vy = 0;
  gravity.releaseBody(r.button, body, { admit: true });
  assert.equal(r.state().phase, 'idle', 'throwing from outside cannot enter the window');
  body.x = 300; gravity.syncBody(body);
  assert.equal(r.state().phase, 'idle', 'later ballistic motion cannot create a new owner');

  body.dragging = true;
  body.x = 20;
  gravity.dragBody(r.button, body);
  body.x = 300;
  gravity.dragBody(r.button, body);
  body.dragging = false;
  gravity.releaseBody(r.button, body, { admit: true });
  assert.equal(r.state().windowKey, target.key, 'release inside takes ownership regardless of the path');
});

test('dragging an owned cat above and across a window never snaps it back', () => {
  const r = runtime({ x: 20, y: 200 });
  const target = sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 });
  const body = attachPlaygroundBody(r, { x: 300, y: 200, dragging: false });
  const gravity = r.window.NekoDesktopWindowGravity;
  r.container.style.left = '300px';
  r.rawSample(target.rect, { windows: [target] });
  gravity.releaseBody(r.button, body, { admit: true });
  assert.equal(r.state().windowKey, target.key);

  body.dragging = true;
  body.y = -100;
  r.container.style.top = '-100px';
  assert.equal(gravity.syncBody(body), false);
  assert.equal(gravity.dragBody(r.button, body), false);
  assert.equal(gravity.isActive(), false);
  assert.equal(body.y, -100, 'window top does not repel the held cat');
  body.x = 20;
  body.y = 200;
  assert.equal(gravity.dragBody(r.button, body), false);
  body.x = 300;
  body.y = 200;
  assert.equal(gravity.dragBody(r.button, body), false,
    'even crossing back into the window does not constrain the held cat');
  body.dragging = false;
  gravity.releaseBody(r.button, body, { admit: true });
  assert.equal(r.state().windowKey, target.key, 'only the final release chooses the owner');
});

test('a transient no-window sample does not constrain the held cat or pre-admit it', () => {
  const r = runtime({ x: 20 });
  r.container.style.left = '300px';
  r.container.style.top = '300px';
  r.drag('return-ball-drag-start', { dragSessionId: 7, screenX: 320, screenY: 320, timestamp: 0 });
  r.drag('return-ball-drag-motion', { dragSessionId: 7, screenX: 340, screenY: 340, timestamp: 20 });
  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  assert.equal(r.window.NekoDesktopWindowGravity.isActive(), false,
    'the busy sample must not admit a partial owner');
  r.rawSample({ x: 200, y: 100, width: 600, height: 650 }, {
    windows: [sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 })],
  });
  assert.equal(r.window.NekoDesktopWindowGravity.isActive(), false,
    'scene arrival cannot take ownership before release');
});

test('a busy release uses its explicit handoff point after Playground advances', () => {
  const r = runtime({ x: 20 });
  const body = attachPlaygroundBody(r, { x: 300, y: 200, vx: 0, vy: 0 });
  const gravity = r.window.NekoDesktopWindowGravity;
  r.rawSample(undefined, { status: 'pending', reason: 'busy' });

  gravity.releaseBody(r.button, body, { admit: true });
  body.x = 305;
  body.y = 210;
  r.rawSample({ x: 200, y: 100, width: 600, height: 650 }, {
    windows: [sceneWindow(1, { x: 200, y: 100, width: 600, height: 650 })],
  });

  assert.equal(gravity.isActive(), true, 'busy sensing must retain the release handoff');
  assert.equal(gravity.getState().windowKey, 'window-1');
  assert.equal(body.x, 300, 'the admitted body returns to the explicit release point');
  assert.equal(body.y, 200);
});

function dragSample(r, reason, x, y, extra = {}) {
  r.drag(`return-ball-drag-${reason}`, {
    dragSessionId: 1, screenX: x, screenY: y, timestamp: r.context.Date.now(), ...extra,
  });
}

function prepareThrow(r, dx = 40, dy = -40) {
  r.container.setAttribute('data-dragging', 'pending');
  dragSample(r, 'start', 300, 300);
  r.container.setAttribute('data-dragging', 'true');
  dragSample(r, 'active');
  r.advance(20); dragSample(r, 'motion', 300 + dx / 2, 300 + dy / 2);
  r.advance(20); dragSample(r, 'motion', 300 + dx, 300 + dy);
  r.container.style.left = '350px'; r.container.style.top = '300px';
}

function releaseThrow(r, extra = {}) {
  r.container.setAttribute('data-dragging', 'false');
  dragSample(r, 'end', undefined, undefined, extra);
}

test('release carries both throw axes into gravity, then falls and rebounds inside the window', () => {
  const r = runtime(); r.sample(); prepareThrow(r); releaseThrow(r);
  assert.equal(r.state().vx, 1000); assert.equal(r.state().vy, -1000);
  const release = r.state(); r.frame();
  assert.ok(r.state().x > release.x && r.state().y < release.y);
  assert.ok(r.state().vy > release.vy, 'gravity decelerates an upward throw immediately');
  r.settle(); contained(r.state()); assert.equal(r.state().phase, 'resting');
});

test('only an actual window impact reports the cat velocity change, even with reduced motion', () => {
  for (const reduceMotion of [false, true]) {
    const r = runtime({reduceMotion});
    const changes = [];
    r.window.nekoCatMind = {recordCatImpact: value => changes.push(value)};
    r.sample();
    prepareThrow(r, 0, 100);
    releaseThrow(r);
    assert.equal(r.state().vy, 1800);
    assert.deepEqual(changes, [], 'press, drag and release are not contacts');
    for (let i = 0; i < 60 && !changes.length; i++) r.frame();
    assert.equal(changes.length, 1);
    assert.equal(changes[0], 1800 - r.state().vy);
    if (reduceMotion) assert.equal(changes[0], 1800);
    else assert.ok(changes[0] > 1800);
    r.settle();
    // A full bounce clears the window floor and strikes it again. Reduced
    // motion settles on the first contact. Repeated resting frames add none.
    assert.equal(changes.filter(value => value > 1200).length, reduceMotion ? 1 : 2);
    assert.ok(changes.every((value, i) => i === 0 || value < changes[i - 1]));
  }
});

test('a drag can start outside gravity and finish inside, with capped downward throw speed', () => {
  const r = runtime({ x: 20 }); r.sample(); assert.equal(r.state().phase, 'idle');
  prepareThrow(r, -2000, 2000); releaseThrow(r);
  assert.equal(r.state().vx, -1800); assert.equal(r.state().vy, 1800);
  r.frame(); contained(r.state()); assert.ok(r.state().y > 300);
});

test('throws use recent motion and survive asynchronous viewport restoration', () => {
  const r = runtime(); r.sample(); prepareThrow(r, 100, 100);
  r.advance(500);
  dragSample(r, 'motion', 400, 400);
  r.advance(20); dragSample(r, 'motion', 380, 380);
  r.advance(20); dragSample(r, 'motion', 360, 360);
  const releasedAt = r.context.Date.now();
  r.advance(600);
  // Origin/viewport changes must not be mistaken for pointer motion.
  r.window.screenX = -100; r.window.screenY = -50;
  releaseThrow(r, { releasedAt });
  assert.equal(r.state().vx, -1000); assert.equal(r.state().vy, -1000);
  r.frame(); contained(r.state());
});

test('stopping, cancelling, or replacing a drag never replays old throw velocity', () => {
  for (const mode of ['stopped', 'cancelled', 'new-drag', 'return']) {
    const r = runtime(); r.sample(); prepareThrow(r);
    if (mode === 'stopped') r.advance(150);
    if (mode === 'new-drag') dragSample(r, 'start', 340, 260);
    if (mode === 'return') r.emit('neko:cat-return-commit');
    releaseThrow(r, { dragCancelled: mode === 'cancelled' });
    if (mode === 'return' || mode === 'cancelled' || mode === 'new-drag') {
      assert.equal(r.state().phase, 'idle', mode);
    } else {
      assert.equal(r.state().vx, 0, mode); assert.equal(r.state().vy, 0, mode);
    }
  }
});

test('unrelated or stale release events cannot consume the current drag', () => {
  const r = runtime(); r.sample(); prepareThrow(r);
  r.drag('return-ball-drag-end', { container: {}, dragSessionId: 1 });
  dragSample(r, 'end', undefined, undefined, { dragSessionId: 0 });
  assert.equal(r.state().phase, 'idle', 'a stale release cannot start gravity during a held drag');
  releaseThrow(r);
  assert.equal(r.state().vx, 1000); assert.equal(r.state().vy, -1000);
});

test('playground release velocity is transferred once without adding the ordinary drag impulse', () => {
  const r = runtime();
  const body = { id: 'cat', element: r.container, x: 350, y: 300, vx: 200, vy: -300, grounded: false };
  r.button.__nekoIdleCat1PlaygroundDropState = { active: true, bodies: new Map([['cat', body]]) };
  r.sample(); prepareThrow(r);
  releaseThrow(r);
  assert.equal(r.state().vx, 200); assert.equal(r.state().vy, -300);
  r.frame(); assert.ok(body.vx < 200 && body.vy > -300);
});

function installDragProducer(r, model, { fromCreation = false } = {}) {
  const containerEvents = new Map(), documentEvents = new Map();
  r.container.addEventListener = (type, callback) => containerEvents.set(type, callback);
  r.container.contains = () => true;
  r.container.querySelector = () => r.button;
  r.context.document.addEventListener = (type, callback) => documentEvents.set(type, callback);
  Object.assign(r.context, {
    AvatarButtonMixin: { methods: {} }, VRMManager: function () {},
    requestAnimationFrame: r.window.requestAnimationFrame, cancelAnimationFrame: r.window.cancelAnimationFrame,
    setTimeout: r.window.setTimeout, clearTimeout: r.window.clearTimeout,
    CustomEvent: function (type, init) { this.type = type; this.detail = init.detail; },
    _getNekoIdleReturnButtonFromContainer: () => r.button,
    _isNekoIdleThoughtBubbleEventHit: () => false,
    _getNekoDesktopVirtualViewportSize: () => ({ width: 1200, height: 900 }),
    _restoreNekoIdleCat1EdgePeekBeforeDrag: () => {},
    _applyNekoIdleCat1EdgePeekAfterDrag: () => {},
  });
  let manager;
  if (model === 'native') {
    const noop = () => {};
    Object.assign(r.context.document, {
      body: { style: style(), dataset: {} }, head: { appendChild: noop },
      getElementById: () => null, createElement: () => ({}),
    });
    r.context.document.documentElement.style = style();
    r.window.__NEKO_MULTI_WINDOW__ = true;
    const { runMigratedPartInContext } = require(path.join(root, 'static/app-part-test-utils.cjs'));
    const rt = {
      mod: {}, S: {},
      MULTI_WINDOW_RETURN_BALL_DRAG_SHRINK_SIZE: 136,
      cleanupMultiWindowReturnBallDrag: noop, clearMultiWindowReturnBallDeferredWork: noop,
      clearReturnBallDragRecoveryTimer: noop, isNativeReturnBallDragDisabled: () => false,
      isIdleCat1PlaygroundActiveForReturnBallDesktopBridge: () => false,
      isNiriPhysicalCropReturnBallDragActive: () => false, isNekoIdleCat1EdgePeekEligible: () => false,
      restoreNekoIdleCat1EdgePeekBeforeDrag: noop, applyNekoIdleCat1EdgePeek: () => false,
      clearNekoIdleCat1EdgePeek: noop, scheduleIdleReturnBallDesktopBridge: noop,
      scheduleIdleReturnBallDesktopDragState: noop, getReturnBallDragScreenRect: () => ({}),
      setPendingNativeModelViewportRestoreBounds: noop,
      getReturnBallDragScreenCoordinate: (value, fallback) => Number.isFinite(value) ? value : fallback,
    };
    r.window.nekoPetDrag = {
      start: () => true, reveal: () => true,
      stop: () => new Promise(resolve => { r.restoreNativeViewport = () => resolve({ x: 0, y: 0, width: 1200, height: 900 }); }),
    };
    runMigratedPartInContext('static/app/app-ui/return-window-drag.js', r.context, { repoRoot: root }).initReturnWindowDrag(rt);
    rt.ensureMultiWindowReturnBallDrag(r.container);
  } else {
    vm.runInContext(fs.readFileSync(path.join(avatar, 'methods-return.js'), 'utf8'), r.context);
    if (model === 'vrm') {
      r.context.AvatarButtonMixin.methods.returnButton(r.context.VRMManager.prototype, model, {});
      const source = fs.readFileSync(path.join(root, 'static/vrm/vrm-ui-buttons.js'), 'utf8');
      vm.runInContext(source.slice(source.indexOf('VRMManager.prototype._setupReturnButtonDrag = function'),
        source.indexOf('VRMManager.prototype._addReturnButtonBreathingAnimation')), r.context);
      manager = new r.context.VRMManager();
    } else {
      manager = {};
      r.context.AvatarButtonMixin.methods.returnButton(manager, model, {});
    }
  }
  if (manager && fromCreation) {
    // Exercise the production initialization gate, not just its drag helper.
    // The button is normally constructed while hidden and revealed later.
    const savedStyle = { ...r.container.style };
    const element = () => ({ style: style(), setAttribute() {}, addEventListener() {}, appendChild() {} });
    const created = [r.container, r.button, r.art, element(), element(), element(), element()];
    r.container.appendChild = () => {};
    r.button.addEventListener = () => {};
    r.button.appendChild = () => {};
    r.context.document.createElement = () => { assert.ok(created.length); return created.shift(); };
    r.context.document.body ||= { style: style(), dataset: {} };
    r.context.document.body.appendChild = () => {};
    Object.assign(r.context, {
      _readNekoAutoGoodbyeVisualTier: () => r.button.getAttribute('data-neko-idle-tier'),
      _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX: 10,
      _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL: 'bubble.gif',
      _NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS: ['item.png'],
      _getNekoIdleReturnAssetUrl: () => 'idle.gif',
      _getNekoIdleThoughtBubbleBgAssetUrl: value => value,
      _getNekoIdleThoughtBubbleItemAssetUrl: value => value,
      _applyNekoIdleReturnPresentation() {},
      _isNekoNativeReturnBallDragDisabled: () => !!r.window.__NEKO_DESKTOP_RUNTIME__?.disableNativeReturnBallDrag,
    });
    manager._avatarPrefix = model;
    manager._avatarButtonOptions = { returnContainerId: `${model}-return-button-container`,
      returnBtnId: `${model}-btn-return`, returnBtnClass: `${model}-return-btn` };
    assert.equal(manager.createReturnButton(), r.container);
    Object.assign(r.container.style, savedStyle);
  } else if (manager) manager._setupReturnButtonDrag(r.container);
  const pointer = (x, y) => ({ button: 0, buttons: 1, target: r.container,
    clientX: x, clientY: y, screenX: x + r.window.screenX, screenY: y + r.window.screenY,
    preventDefault() { this.defaultPrevented = true; }, stopImmediatePropagation() { this.stopped = true; }, stopPropagation() {},
  });
  return {
    down: (x, y) => { const event = pointer(x, y); containerEvents.get('mousedown')(event); return event; },
    move: (x, y) => documentEvents.get('mousemove')(pointer(x, y)),
    up: () => documentEvents.get('mouseup')(pointer(400, 220)),
    touchDown: (x, y, event = { ...pointer(x, y), touches: [pointer(x, y)] }) => {
      containerEvents.get('touchstart')(event);
      return event;
    },
    touchMove: (x, y) => documentEvents.get('touchmove')({ ...pointer(x, y), touches: [pointer(x, y)] }),
    touchUp: () => documentEvents.get('touchend')({ type: 'touchend', changedTouches: [pointer(400, 220)] }),
    cancel: () => documentEvents.get('touchcancel')({ type: 'touchcancel' }),
  };
}

function installPlaygroundPointerDrag(r) {
  const body = attachPlaygroundBody(r, { width: 122, height: 122 });
  const state = r.button.__nekoIdleCat1PlaygroundDropState;
  Object.assign(state, { container: r.container, pointerBodyId: '', pointerId: null, draggingBodyId: '', phase: 'settled',
    token: 1, lastTickAt: 0, maxDeltaMs: 50, gravityPxPerSecond2: 2600 });
  Object.assign(r.context, {
    _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX: 5,
    _NEKO_IDLE_CAT1_PLAYGROUND_AIR_ASSET_URL: 'air.gif',
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SWEEP_STEP_PX: 16,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX: 24,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS: 56,
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC: 220,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_SPEED_FACTOR: 0.45,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_MIN_VELOCITY_PX_PER_SEC: 20,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SPEED_DECAY_AT_60HZ: 0.85,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_EJECT_MAX_PX: 24,
    _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx: () => ({ left: 0, right: 0, top: 0, bottom: 0 }),
    _getNekoIdleCat1PlaygroundViewportBottomPx: () => r.window.innerHeight,
    _getNekoIdleCat1PlaygroundViewportTopPx: () => 0,
    _getNekoIdleCat1PlaygroundViewportLeftPx: () => 0,
    _getNekoIdleCat1PlaygroundViewportRightPx: () => r.window.innerWidth,
  });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  for (const name of ['_isNekoIdleCat1PlaygroundEntryPending', '_isNekoIdleCat1PlaygroundEntryOrDropActive',
    '_isNekoIdleCat1PlaygroundCapabilityBlocked', '_getNekoIdleCat1PlaygroundScreenPoint',
    '_recordNekoIdleCat1PlaygroundPointerSample', '_dispatchNekoIdleCat1PlaygroundDragState',
    '_resolveNekoIdleCat1PlaygroundPointerClient', '_setNekoIdleCat1PlaygroundBodyPosition',
    '_applyNekoIdleCat1PlaygroundBodyRotation', '_updateNekoIdleCat1PlaygroundBodyBounds',
    '_beginNekoIdleCat1PlaygroundCollisionDeformation',
    '_handleNekoIdleCat1PlaygroundPointerDownForBody',
    '_handleNekoIdleCat1PlaygroundPointerMove', '_resolveNekoIdleCat1PlaygroundBodyCollisions',
    '_getNekoIdleCat1PlaygroundDragPushVelocity', '_getNekoIdleCat1PlaygroundDragResolveOptions',
    '_getNekoIdleCat1PlaygroundPointerEventTime',
    '_stepNekoIdleCat1PlaygroundPhysics', '_startNekoIdleCat1PlaygroundPhysics']) {
    const start = source.indexOf(`function ${name}(`);
    assert.notEqual(start, -1, name);
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
  }
  let physicsSteps = 0;
  const stepPhysics = r.context._stepNekoIdleCat1PlaygroundPhysics;
  r.context._stepNekoIdleCat1PlaygroundPhysics = (...args) => {
    physicsSteps++;
    return stepPhysics(...args);
  };
  const journeySource = fs.readFileSync(path.join(avatar, 'idle-journey-and-presentation.js'), 'utf8');
  const positionStart = journeySource.indexOf('function _setNekoIdleCat1ContainerPosition(');
  vm.runInContext(journeySource.slice(positionStart, journeySource.indexOf('\n}', positionStart) + 2), r.context);
  const pointer = (x, y) => ({ pointerId: 17, button: 0, buttons: 1,
    clientX: x, clientY: y, screenX: x + r.window.screenX, screenY: y + r.window.screenY,
    stopPropagation() {}, preventDefault() {} });
  return {
    body, state, physicsSteps: () => physicsSteps,
    down: (x, y) => r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, body, pointer(x, y)),
    move: (x, y) => r.context._handleNekoIdleCat1PlaygroundPointerMove(r.button, pointer(x, y)),
  };
}

for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) for (const input of ['mouse', 'touch']) {
  test(`Playground ${model} ${input} drag has one position owner while moving and stationary`, () => {
    const r = runtime({ model });
    r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
    const ordinary = installDragProducer(r, model, { fromCreation: true });
    const playground = installPlaygroundPointerDrag(r);
    let ordinaryStarts = 0;
    r.window.addEventListener('neko:return-ball-manual-move', event => {
      if (event.detail.reason === 'return-ball-drag-start' && event.detail.source !== 'cat1-playground') ordinaryStarts++;
    });
    assert.equal(playground.down(360, 260), true);
    const compatibilityEvent = input === 'mouse' ? ordinary.down(360, 260) : ordinary.touchDown(360, 260);
    assert.notEqual(compatibilityEvent.defaultPrevented, true, 'ordinary dragging must leave Playground input untouched');
    for (const [x, y] of [[400, 220], [400, 220], [420, 240]]) {
      assert.equal(playground.move(x, y), true);
      if (input === 'mouse') ordinary.move(x, y); else ordinary.touchMove(x, y);
      r.frame();
      assert.equal(r.container.style.transform, 'none', 'compatibility events must not add a second displacement');
      assert.equal(parseFloat(r.container.style.left), x - 60);
      assert.equal(parseFloat(r.container.style.top), y - 60);
      const position = [playground.body.x, playground.body.y, r.container.style.left, r.container.style.top];
      const stepsBeforeRest = playground.physicsSteps();
      for (let frame = 0; frame < 12; frame++) r.frame();
      assert.ok(playground.physicsSteps() > stepsBeforeRest, 'the production physics loop must run while held stationary');
      assert.deepEqual([playground.body.x, playground.body.y, r.container.style.left, r.container.style.top], position,
        'a held stationary pointer must keep the cat at its last pointer position');
    }
    assert.equal(ordinaryStarts, 0, 'the ordinary drag must not start alongside Playground');
    assert.equal(r.container.getAttribute('data-dragging'), null);
  });

  test(`pending Playground entry blocks ordinary ${model} ${input} drag`, () => {
    const r = runtime({ model });
    r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
    const ordinary = installDragProducer(r, model, { fromCreation: true });
    const playground = installPlaygroundPointerDrag(r);
    playground.state.active = false;
    r.button.__nekoIdleCat1PlaygroundPendingEntry = {};
    const position = [r.container.style.left, r.container.style.top, r.container.style.transform];
    const compatibilityEvent = input === 'mouse' ? ordinary.down(360, 260) : ordinary.touchDown(360, 260);
    assert.notEqual(compatibilityEvent.defaultPrevented, true, 'pending Playground input must not be cancelled');
    if (input === 'mouse') {
      ordinary.move(400, 220); ordinary.up();
    } else {
      ordinary.touchMove(400, 220); ordinary.touchUp();
    }
    r.frame();
    assert.deepEqual([r.container.style.left, r.container.style.top, r.container.style.transform], position);
    assert.equal(r.container.getAttribute('data-dragging'), null);
  });
}

test('real DOM drag producers for every model hand their release to the shared gravity layer', () => {
  for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
    const r = runtime({ model }); r.sample();
    const pointer = installDragProducer(r, model);
    pointer.down(360, 260);
    r.advance(20); pointer.move(380, 240); r.frame(16);
    r.advance(20); pointer.move(400, 220); pointer.up();
    if (model !== 'vrm') { r.frame(100); r.frame(100); }
    assert.ok(r.state().vx > 500 && r.state().vy < -500, model);
    assert.equal(r.container.getAttribute('data-dragging'), 'false');
    assert.equal(r.container.getAttribute('data-neko-return-click-suppressed'), 'true');
    const before = r.state(); r.frame();
    assert.ok(r.state().x > before.x && r.state().y < before.y, model);
  }
});

test('Windows button creation wires every cat provider for continuous drag, including later appearance switches', () => {
  for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
    for (const initialAppearance of ['cat', 'ball']) {
      const r = runtime({ model });
      r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
      r.sample();
      const native = installDragProducer(r, 'native');
      r.window.nekoPetDrag.start = () => { throw new Error('must not shrink the carrier'); };
      r.setAppearance(initialAppearance);
      const dom = installDragProducer(r, model, { fromCreation: true });
      r.setAppearance('cat');
      assert.ok(!native.down(360, 260).stopped, model);
      dom.down(360, 260);
      r.advance(20); dom.move(380, 240); r.frame();
      r.advance(20); dom.move(400, 220); dom.up();
      assert.equal(r.container.getAttribute('data-dragging'), 'false', 'no two-frame handoff wait');
      assert.ok(r.state().vx > 500 && r.state().vy < -500, model);
      const released = r.container.getBoundingClientRect();
      assert.ok(Math.abs(r.state().x - released.x) < 0.01);
      assert.ok(Math.abs(r.state().y - released.y) < 0.01);
      assert.equal(r.context._isNekoIdleReturnPending(r.button), true, 'the real click guard is still set');
      for (let i = 0; i < 8; i++) {
        assert.notEqual(r.container.style.opacity, '0');
        assert.notEqual(r.container.style.visibility, 'hidden');
        assert.equal(r.context.document.body.dataset.nekoBallDrag, undefined);
        r.frame();
        assert.notEqual(r.state().phase, 'idle', 'click suppression must not stop the following physics frame');
      }
      assert.ok(r.state().x > released.x + 10, 'the cat keeps its horizontal throw');
    }
  }
});

test('Windows native touch capture lets every continuous cat drag reach its DOM owner', () => {
  for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
    const r = runtime({ model });
    r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
    r.sample();
    const native = installDragProducer(r, 'native');
    r.window.nekoPetDrag.start = () => { throw new Error('continuous touch must not shrink the carrier'); };
    const dom = installDragProducer(r, model, { fromCreation: true });
    const event = native.touchDown(360, 260);
    assert.ok(!event.stopped, `${model}: capture must let touchstart propagate`);
    assert.ok(!event.defaultPrevented, `${model}: native capture must not suppress continuous touch`);
    dom.touchDown(360, 260, event);
    r.advance(20); dom.touchMove(380, 240); r.frame();
    r.advance(20); dom.touchMove(400, 220); dom.touchUp();
    assert.equal(r.container.getAttribute('data-dragging'), 'false', model);
    assert.ok(r.state().vx > 500 && r.state().vy < -500, `${model}: touch release must transfer velocity`);
  }
});

test('native touch still owns balls and non-Windows cats, and respects edge locks', () => {
  for (const [platform, appearance] of [['win32', 'ball'], ['darwin', 'cat']]) {
    const r = runtime();
    r.window.__NEKO_DESKTOP_RUNTIME__ = { platform };
    r.setAppearance(appearance);
    const native = installDragProducer(r, 'native');
    let starts = 0;
    r.window.nekoPetDrag.start = () => { starts++; return false; };
    const event = native.touchDown(360, 260);
    assert.equal(starts, 1, `${platform}/${appearance}: native owner must still start`);
    assert.equal(event.stopped, true);
    assert.equal(event.defaultPrevented, true);
  }
  const r = runtime();
  r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
  const native = installDragProducer(r, 'native');
  r.window.NekoEdgePeekController = { shouldBlockReturnBallDrag: () => true };
  r.window.nekoPetDrag.start = () => { throw new Error('edge lock must block drag'); };
  assert.equal(native.touchDown(360, 260).stopped, true);
});

test('a fresh edge attachment lets all avatar providers start a second cat drag despite edge lock', () => {
  for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
    const r = runtime({ model });
    r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
    r.sample();
    const drag = installDragProducer(r, model, { fromCreation: true });
    r.container.setAttribute('data-edge-peek-locked', 'true');
    r.window.NekoCatArtInput = { canRedragDuringEdgeEntry: target => target === r.container };
    drag.down(360, 260);
    r.advance(20); drag.move(380, 240); r.frame(16);
    assert.equal(r.container.getAttribute('data-dragging'), 'true', model);
    drag.up();
    if (model !== 'vrm') { r.frame(100); r.frame(100); }
    assert.equal(r.container.getAttribute('data-dragging'), 'false', model);
  }
});

test('window edges and inherited Live2D anchors allow direct mouse and touch drags with edge locking enabled', () => {
  for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
    const placements = [
      ['desktop-window', 'left', 'is-cat1-desktop-window-edge-peeking'],
      ['top-edge', 'top', 'is-cat1-desktop-window-top-edge-active'],
    ];
    if (model === 'live2d') placements.push(['live2d-edge-peek', 'left']);
    for (const [mode, edge, visualClass] of placements) {
      for (const input of ['mouse', 'touch']) {
        const r = runtime({ model });
        r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
        r.window.edgePeekLockEnabled = true;
        r.sample();
        const drag = installDragProducer(r, model, { fromCreation: true });
        r.container.setAttribute('data-neko-goodbye-idle-appearance', 'cat');
        r.container.toggleAttribute = (name, force) => {
          if (force) r.container.setAttribute(name, '');
          else r.container.removeAttribute(name);
        };
        runMigratedPartInContext(
          'static/avatar/avatar-ui-buttons/edge-peek-controller.js',
          r.context,
          { repoRoot: root },
        ).initEdgePeekController();
        r.window.NekoEdgePeekController.begin({
          button: r.button, container: r.container, mode, edge, phase: 'peeking',
        });
        if (visualClass) r.button.classList.add(visualClass);
        else r.container.setAttribute('data-neko-live2d-peek-anchor', edge);
        const label = `${model}/${mode}/${input}`;
        if (input === 'mouse') drag.down(360, 260);
        else drag.touchDown(360, 260);
        assert.equal(r.container.style.cursor, 'grabbing', label);
        r.advance(20);
        if (input === 'mouse') drag.move(380, 240);
        else drag.touchMove(380, 240);
        r.frame(16);
        assert.equal(r.container.getAttribute('data-dragging'), 'true', label);
        if (input === 'mouse') drag.up();
        else drag.touchUp();
        if (model !== 'vrm') { r.frame(100); r.frame(100); }
        assert.equal(r.container.getAttribute('data-dragging'), 'false', label);
      }
    }
  }
});

test('actual return transitions still interrupt a throw even while drag clicks are suppressed', () => {
  const r = runtime();
  r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
  r.sample();
  const pointer = installDragProducer(r, 'live2d', { fromCreation: true });
  pointer.down(360, 260);
  r.advance(20); pointer.move(380, 240);
  r.advance(20); pointer.move(400, 220); pointer.up();
  assert.equal(r.state().phase, 'falling');
  assert.equal(r.context._isNekoIdleReturnPending(r.button), true);
  r.container.setAttribute('data-neko-model-cat-transitioning', 'cat-to-model');
  r.frame();
  assert.equal(r.state().phase, 'idle');
  r.sample();
  assert.equal(r.state().phase, 'idle', 'window facts must not restart physics during return');
});

test('continuous drag is limited to Windows Playground cats, including entry from outside a window', () => {
  const r = runtime();
  r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
  const gravity = r.window.NekoDesktopWindowGravity;
  assert.equal(gravity.isActive(), false);
  assert.equal(gravity.usesContinuousDrag(r.container), true);
  r.emit('neko:idle-cat1-playground-state', { active: false });
  assert.equal(gravity.usesContinuousDrag(r.container), false, 'ordinary cats retain native carrier dragging');
  r.emit('neko:idle-cat1-playground-state', { active: true });
  assert.equal(gravity.usesContinuousDrag(r.container), true, 'Playground entry enables continuous drag before window admission');
  r.setAppearance('ball');
  assert.equal(gravity.usesContinuousDrag(r.container), false);
  r.setAppearance('cat');
  r.window.__NEKO_DESKTOP_RUNTIME__.platform = 'linux';
  assert.equal(gravity.usesContinuousDrag(r.container), false);
});

test('real native drag completion preserves the pointer-release time across IPC and viewport waits', async () => {
  for (const cancelled of [false, true]) {
    const r = runtime(); r.sample(); const pointer = installDragProducer(r, 'native');
    const facts = [];
    r.window.addEventListener('neko:return-ball-manual-move', ({ detail }) => {
      if (detail.reason.startsWith('return-ball-drag-')) facts.push(detail);
    });
    pointer.down(360, 260);
    r.advance(20); pointer.move(380, 240);
    r.advance(20); pointer.move(400, 220);
    if (cancelled) pointer.cancel(); else pointer.up();
    r.advance(600); r.restoreNativeViewport();
    await new Promise(resolve => setImmediate(resolve));
    r.frame(100); r.frame(100);
    assert.equal(facts[0].reason, 'return-ball-drag-start');
    assert.equal(facts.at(-1).reason, 'return-ball-drag-end');
    assert.ok(facts[0].activityId && facts.every(fact => fact.activityId === facts[0].activityId));
    assert.equal(r.container.getAttribute('data-dragging'), 'false');
    if (cancelled) {
      assert.equal(r.state().phase, 'idle');
    } else {
      assert.equal(r.state().vx, 1000);
      assert.equal(r.state().vy, -1000);
    }
  }
});

test('each lifecycle interruption clears physics without restoring an obsolete position', () => {
  for (const interrupt of [
    r => r.sample(null),
    r => r.sample({}, { status: 'unavailable', reason: 'read-failed' }),
    r => r.sample(undefined, { sessionId: 'new-session' }),
    r => r.sample({ x: 200, y: 100, width: 20, height: 20 }),
    r => r.emit('neko:cat-return-commit'),
    r => r.emit('neko:goodbye-state-cleared'),
    r => { r.setAppearance('ball'); r.frame(); },
    r => r.remove(),
  ]) {
    const r = runtime(); r.sample(); r.frame();
    r.gate.action = true; // Isolate gravity cleanup from newly eligible edge presentations.
    r.container.style.left = '550px';
    interrupt(r);
    assert.equal(r.state().phase, 'idle');
    assert.equal(r.resources().frames, 0);
    assert.equal(r.resources().observers, 0);
    assert.equal(r.container.style.left, '550px');
    assert.equal(r.button.classList.contains('is-desktop-window-gravity'), false);
    assert.equal(r.button.classList.contains('is-neko-collision-deforming'), false);
    assert.equal(r.button.style.getPropertyValue('--neko-collision-scale-y'), '');
  }
});

test('native coordinates use DIP once and all avatar providers share the same runner', () => {
  for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
    const r = runtime({ model, screenX: -1200, screenY: -100, devicePixelRatio: 2 });
    r.sample({ x: -1000, y: 0, width: 600, height: 650 }); r.settle();
    assert.equal(r.state().phase, 'resting');
    assert.ok(r.state().bounds.left < 200 && r.state().bounds.left > 170);
    contained(r.state());
  }
});

test('an origin change keeps the cat on the window under its corrected position', () => {
  const r = runtime({ x: 300 });
  const front = sceneWindow(1, { x: 250, y: 80, width: 200, height: 700 });
  const back = sceneWindow(2, { x: 0, y: 0, width: 1200, height: 900 });
  r.sample(front.rect, { windows: [front, back] });
  r.settle();
  assert.equal(r.state().windowKey, front.key);
  const beforeX = r.state().x;
  r.window.screenX = 100;
  r.advance(200);
  r.sample(front.rect, { windows: [front, back] });
  assert.equal(r.state().windowKey, front.key, 'the corrected position still sits in the front window');
  assert.equal(r.state().x + 100, beforeX);
  contained(r.state());
});

test('a renderer origin change preserves desktop position without treating it as a moving wall', () => {
  const r = runtime(); r.sample(); r.settle(); r.sample();
  const before = r.state();
  r.window.screenX = 100; r.window.screenY = 50;
  r.advance(200); r.sample();
  const after = r.state();
  assert.equal(after.x + 100, before.x);
  assert.equal(after.y + 50, before.y);
  assert.equal(after.vx, 0); assert.equal(after.vy, 0);
  contained(after);
});

test('moving the window during a stationary press resumes with containment and no stale impulse', () => {
  const r = runtime(); r.sample(); r.settle();
  r.drag('return-ball-drag-start');
  const before = r.container.style.top;
  r.advance(200); r.sample({ x: 200, y: 20, width: 600, height: 650 });
  assert.equal(r.container.style.top, before);
  r.drag('return-ball-drag-end');
  contained(r.state());
  assert.equal(r.state().vy, 0);
});

test('only missing containment, return and a held pointer prevent gravity; action gates do not', () => {
  for (const settings of [{ x: 20 }, { y: 20 }]) {
    const r = runtime(settings); r.sample(); assert.equal(r.state().phase, 'idle');
  }
  for (const key of ['transition', 'compact', 'edge', 'action', 'journey', 'playground']) {
    const r = runtime(); r.gate[key] = true; r.sample();
    assert.equal(r.state().phase, 'falling', key);
    r.frame(32);
    assert.ok(r.state().y > 200, key);
  }
  const returning = runtime(); returning.gate.return = true; returning.sample();
  assert.equal(returning.state().phase, 'idle');
  const held = runtime(); held.container.setAttribute('data-dragging', 'true'); held.sample();
  assert.equal(held.state().phase, 'idle');
});

test('hover, eating, stretching, playing and sleeping keep their art while gravity continues', () => {
  for (const tier of ['cat1', 'cat2', 'cat3']) {
    for (const action of ['hover', 'eating', 'stretching', 'playing', 'sleeping']) {
      const r = runtime();
      r.button.setAttribute('data-neko-idle-tier', tier);
      r.button.classList.add(`is-cat1-${action}`);
      r.art.src = `${action}.gif`;
      r.art.__nekoIdleHoverSrc = action === 'hover' ? r.art.src : '';
      r.gate.action = true;
      r.sample(); r.frame(32);
      assert.ok(r.state().y > 200, `${tier}/${action}`);
      assert.equal(r.art.src, `${action}.gif`);
      assert.equal(r.button.classList.contains(`is-cat1-${action}`), true);
      assert.equal(r.window.NekoDesktopWindowInteractions.isActive(), false);
      r.settle(); assert.equal(r.state().phase, 'resting');
    }
  }
});

test('tier changes and playground entry preserve position, momentum and the shared gravity lifetime', () => {
  const r = runtime(); r.sample(); r.frame(32);
  for (const tier of ['cat2', 'cat3', 'cat1']) {
    const before = r.state();
    r.button.setAttribute('data-neko-idle-tier', tier);
    r.emit('neko:auto-goodbye:state-change', { type: 'visual-tier', tier });
    assert.equal(r.state().vy, before.vy);
    r.frame(32); assert.ok(r.state().y > before.y);
  }
  r.emit('neko:idle-cat1-playground-state', { active: true });
  assert.equal(r.state().phase, 'falling');
});

test('stale movement plans cannot overwrite airborne momentum and work again after landing', () => {
  const r = runtime(); r.sample();
  const source = fs.readFileSync(path.join(avatar, 'idle-journey-and-presentation.js'), 'utf8');
  for (const name of ['_setNekoIdleCat1ContainerPosition', '_easeNekoIdleCat1PairMove', '_applyNekoIdleCat1PairMovePlan']) {
    const start = source.indexOf(`function ${name}(`);
    const end = source.indexOf('\n}', start) + 2;
    vm.runInContext(source.slice(start, end), r.context);
  }
  const plan = { container: r.container, catStartLeft: 300, catStartTop: 200, dx: 60, dy: -80 };
  for (let i = 1; i <= 30; i++) {
    r.frame();
    const before = r.state();
    r.context._applyNekoIdleCat1PairMovePlan(plan, i / 30);
    assert.ok(r.state().y >= before.y, 'the captured action start must not reset falling');
    assert.equal(r.state().x, before.x, 'walking must not override the airborne position');
    contained(r.state());
  }
  assert.ok(r.state().y > 350);
  assert.equal(r.state().x, 300);
  const target = r.window.NekoDesktopWindowGravity.constrainTarget(r.container, { left: 5000, top: 0 });
  assert.equal(target.left, r.state().bounds.right);
  assert.equal(target.top, r.state().bounds.top);
  r.settle();
  r.context._setNekoIdleCat1ContainerPosition(r.container, 360, 0);
  assert.equal(r.state().x, 360);
  r.context._setNekoIdleCat1ContainerPosition(r.container, 5000, 0);
  contained(r.state());
});

function installJourneyGravityBridge(r) {
  // Journey states are supplied by each takeoff/landing scenario below.
  r.context._getNekoIdleCat1Journey = button =>
    button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
  loadAvatarFunction(r, 'idle-playground.js', '_isNekoIdleCat1PlaygroundDropActive');
  const documentListeners = new Map();
  r.context.document.addEventListener = (type, callback) => {
    if (!documentListeners.has(type)) documentListeners.set(type, []);
    documentListeners.get(type).push(callback);
  };
  r.context.document.dispatchEvent = event => {
    for (const callback of documentListeners.get(event.type) || []) callback(event);
  };
  const source = fs.readFileSync(path.join(avatar, 'idle-journey-and-presentation.js'), 'utf8');
  for (const name of ['_pauseNekoIdleCat1JourneyForGravity', '_ensureNekoIdleReturnPresentationBridge',
    '_stepNekoIdleCat1Walk', '_startNekoIdleCat1Walk', '_scheduleNekoIdleCat1WalkStart',
    '_prepareNekoIdleCat1PairMoveStart', '_canScheduleNekoIdleCat1PairMove',
    '_stepNekoIdleCat1PairMove', '_finishNekoIdleCat1PairMove', '_syncNekoIdleCat1Journey']) {
    const start = source.indexOf(`function ${name}(`);
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
  }
  r.journeyCancellations = []; r.journeySyncs = 0;
  r.context._cancelNekoIdleCat1Journey = (button, options) => {
    r.journeyCancellations.push(options);
    const state = button.__nekoIdleCat1Journey;
    state.substate = 'idle'; state.pairMovePlan = null; state.pairMoveFrame = 0;
    state.pendingWalkTimer = 0; state.pendingWalkReady = false; state.frame = 0;
    if (options.resetArt) r.art.src = 'idle.gif';
  };
  r.context._scheduleNekoIdleCat1JourneySync = () => { r.journeySyncs++; };
  Object.assign(r.context, {
    _readNekoAutoGoodbyeVisualTier: () => 'cat1', _NEKO_GOODBYE_IDLE_APPEARANCE_BALL: 'ball',
    _syncNekoIdleSleepSoundForTier() {}, _syncNekoIdleCat1AmbientSoundForTier() {},
  });
  r.context._ensureNekoIdleReturnPresentationBridge();
}

test('gravity interrupts locomotion on takeoff, blocks all walk entry points and resumes only after settling', () => {
  const r = runtime(); installJourneyGravityBridge(r);
  const state = r.button.__nekoIdleCat1Journey = {
    profile: { walkingSubstate: 'walking', idleSubstate: 'idle' }, substate: 'walking', frame: 7,
  };
  r.art.src = 'walk.gif';
  r.sample();
  assert.equal(r.art.src, 'idle.gif');
  assert.equal(state.frame, 0);
  assert.equal(r.journeyCancellations.length, 1);
  assert.equal(r.journeyCancellations[0].reason, 'window-gravity-moving');
  for (const name of ['_stepNekoIdleCat1Walk', '_startNekoIdleCat1Walk', '_scheduleNekoIdleCat1WalkStart',
    '_prepareNekoIdleCat1PairMoveStart', '_stepNekoIdleCat1PairMove', '_syncNekoIdleCat1Journey']) {
    r.context[name](r.button);
  }
  assert.equal(r.context._canScheduleNekoIdleCat1PairMove(r.button, state), false);
  assert.equal(r.journeySyncs, 0);
  r.settle();
  assert.equal(r.window.NekoDesktopWindowGravity.canWalk(r.button), true);
  assert.equal(r.journeySyncs, 1);
  r.sample();
  assert.equal(r.journeySyncs, 1, 'stationary samples must not restart actions');
  state.pairMovePlan = { dx: 100 }; state.pairMoveFrame = 5; r.art.src = 'walk.gif';
  r.advance(100); r.sample({ x: 200, y: 20, width: 600, height: 650 });
  assert.equal(state.pairMovePlan, null);
  assert.equal(state.pairMoveFrame, 0);
  assert.equal(r.art.src, 'idle.gif');
  assert.equal(r.window.NekoDesktopWindowGravity.canWalk(r.button), false);
  r.settle();
  assert.equal(r.journeySyncs, 2);
});

test('airborne journey checks clear delayed walks while preserving non-movement artwork', () => {
  for (const action of ['eat', 'stretch', 'play', 'sleep']) {
    const r = runtime(); installJourneyGravityBridge(r);
    r.button.__nekoIdleCat1Journey = {
      profile: { walkingSubstate: 'walking' }, substate: 'idle', pendingWalkTimer: 99,
    };
    r.art.src = `${action}.gif`;
    r.sample(); r.frame();
    assert.ok(r.state().y > 200);
    assert.equal(r.art.src, `${action}.gif`);
    assert.equal(r.button.__nekoIdleCat1Journey.pendingWalkTimer, 0);
    assert.equal(r.journeyCancellations[0].resetArt, false);
  }
});

test('a collision during a movement step cannot rearm its cancelled frame or report a completed move', () => {
  for (const finish of [false, true]) {
    const r = runtime(); installJourneyGravityBridge(r); r.sample(); r.settle(); r.sample();
    const plan = { container: r.container, chatMode: 'solo', durationMs: 1000 };
    const state = r.button.__nekoIdleCat1Journey = {
      profile: { walkingSubstate: 'walking' }, substate: 'idle', pairMovePlan: plan, pairMoveFrame: 0,
    };
    r.context._canNekoIdleCat1MoveSoloWithExpandedChat = () => true;
    r.context._applyNekoIdleCat1PairMovePlan = () => {
      r.advance(100); r.sample({ x: 200, y: 20, width: 600, height: 650 });
    };
    if (finish) r.context._finishNekoIdleCat1PairMove(r.button);
    else r.context._stepNekoIdleCat1PairMove(r.button, 1000, 1016);
    assert.equal(state.pairMovePlan, null);
    assert.equal(state.pairMoveFrame, 0);
    r.settle();
    assert.equal(r.window.NekoDesktopWindowGravity.canWalk(r.button), true);
  }
});

test('playground uses one gravity clock, preserves body impulses and shares moving window walls', () => {
  const r = runtime();
  const body = { id: 'cat', element: r.container, x: 300, y: 200, vx: 0, vy: 0,
    grounded: false, dragging: false, width: 122, height: 122 };
  r.button.__nekoIdleCat1PlaygroundDropState = { active: true, bodies: new Map([['cat', body]]) };
  const control = runtime(); r.sample(); control.sample();
  for (let i = 0; i < 20; i++) {
    r.frame(); control.frame();
    assert.equal(r.window.NekoDesktopWindowGravity.stepBody(r.button, body, 1000 + (i + 1) * 16), true);
    assert.ok(Math.abs(r.state().y - control.state().y) < 0.01, 'no double gravity');
  }
  body.vx = 200; body.vy = -400;
  r.window.NekoDesktopWindowGravity.syncBody(body);
  r.frame(); assert.ok(r.state().vy < -350, 'retain toy/throw impulse');
  r.settle();
  assert.equal(body.grounded, true); assert.equal(body.floorY, r.state().bounds.bottom);
  r.sample(); r.advance(200); r.sample({ x: 200, y: 20, width: 600, height: 650 });
  assert.ok(body.vy < -400); assert.equal(body.vy, r.state().vy);
  contained(r.state());
});

test('a ceiling that passes a grounded desktop cat clears the stale landing', () => {
  const r = runtime();
  const body = {
    id: 'cat', x: 300, y: 40, vx: 0, vy: 0, grounded: true,
    width: 122, height: 122, floorY: 778, ceilingY: 0, wallLeft: 0, wallRight: 400,
  };
  Object.assign(r.context, {
    _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx: () => ({ left: 0, right: 0, top: 0, bottom: 0 }),
    _getNekoIdleCat1PlaygroundViewportBottomPx: () => 900,
    _getNekoIdleCat1PlaygroundViewportTopPx: () => 120,
    _getNekoIdleCat1PlaygroundViewportLeftPx: () => 0,
    _getNekoIdleCat1PlaygroundViewportRightPx: () => r.window.innerWidth,
    _setNekoIdleCat1PlaygroundBodyPosition: () => {},
  });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  for (const name of ['_updateNekoIdleCat1PlaygroundBodyBounds', '_reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange']) {
    const start = source.indexOf(`function ${name}(`);
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
  }
  r.context._reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange(body);
  assert.equal(body.y, 120);
  assert.equal(body.vy, 0);
  assert.equal(body.grounded, false);
});

test('a desktop landing bounces, and a soft or reduced-motion landing settles', () => {
  function land(options) {
    const r = runtime(options);
    const yarn = { id: 'yarn', x: 450, y: 849.8, vx: 40, vy: options.vy, grounded: false, width: 50, height: 50 };
    r.button.__nekoIdleCat1PlaygroundDropState = { active: true, token: 1, phase: 'dropping',
      bodies: new Map([['yarn', yarn]]), gravityPxPerSecond2: 2600, maxDeltaMs: 50, lastTickAt: 1000 };
    Object.assign(r.context, {
      _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx: () => ({ left: 0, right: 0, bottom: 0 }),
      _getNekoIdleCat1PlaygroundViewportBottomPx: () => 900,
      _getNekoIdleCat1PlaygroundViewportTopPx: () => 0,
      _getNekoIdleCat1PlaygroundViewportLeftPx: () => 0,
      _getNekoIdleCat1PlaygroundViewportRightPx: () => r.window.innerWidth,
      _shouldNekoIdleCat1PlaygroundBodySettleRotation: () => true,
      _stepNekoIdleCat1PlaygroundBodyRotation: () => false,
      _stepNekoIdleCat1PlaygroundBodyRestRotation: () => false,
      _isNekoIdleCat1PlaygroundBodyRotating: () => false,
      _isNekoIdleCat1PlaygroundBodySettlingRotation: () => false,
      _isNekoIdleCat1PlaygroundBodyRestRotationPending: () => false,
      _resolveNekoIdleCat1PlaygroundBodyCollisions: () => false,
      _setNekoIdleCat1PlaygroundBodyPosition: () => {},
      _installNekoIdleCat1PlaygroundPointerListeners: () => {},
      _setNekoIdleReturnArtSource: () => {},
      _getNekoIdleReturnAssetUrl: () => '',
      _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING: 1,
      _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING: 1,
      _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION: 0.42,
      _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION: 0.52,
      _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC: 38,
      _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC: 3,
    });
    const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
    for (const name of ['_beginNekoIdleCat1PlaygroundCollisionDeformation',
      '_stepNekoIdleCat1PlaygroundPhysics', '_updateNekoIdleCat1PlaygroundBodyBounds']) {
      const start = source.indexOf(`function ${name}(`);
      vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
    }
    r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, 1016);
    return yarn;
  }
  const bounced = land({ vy: 400 });
  assert.equal(bounced.y, 850);
  assert.ok(bounced.vy < -200, 'a hard desktop landing rebounds');
  assert.equal(bounced.grounded, false);
  const settled = land({ vy: -10 });
  assert.equal(settled.y, 850);
  assert.equal(settled.vy, 0);
  assert.equal(settled.grounded, true);
  const reduced = land({ vy: 400, reduceMotion: true });
  assert.equal(reduced.vy, 0);
  assert.equal(reduced.grounded, true);
});

test('only grounded yarn bodies use the stronger horizontal damping', () => {
  const r = runtime({ web: true });
  const makeBody = (id, x, grounded, customDamping = null) => ({
    id, x, y: grounded ? 850 : 400, vx: 100, vy: 0, grounded,
    width: 50, height: 50, floorY: 850, ceilingY: 0, wallLeft: 0, wallRight: 1150,
    groundHorizontalDampingAt60Hz: customDamping,
  });
  const cat = makeBody('cat', 100, true);
  const question = makeBody('question-block', 300, true);
  const yarn = makeBody('yarn', 500, true, 0.90);
  const airborneYarn = makeBody('desktop-yarn', 700, false, 0.90);
  r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, token: 1, phase: 'settled',
    bodies: new Map([
      ['cat', cat], ['question-block', question], ['yarn', yarn], ['desktop-yarn', airborneYarn],
    ]),
    gravityPxPerSecond2: 0, maxDeltaMs: 50, lastTickAt: 1000, frame: 0,
  };
  Object.assign(r.context, {
    _updateNekoIdleCat1PlaygroundBodyBounds: () => {},
    _shouldNekoIdleCat1PlaygroundBodySettleRotation: () => false,
    _stepNekoIdleCat1PlaygroundBodyRotation: () => false,
    _stepNekoIdleCat1PlaygroundBodyRestRotation: () => false,
    _isNekoIdleCat1PlaygroundBodyRotating: () => false,
    _isNekoIdleCat1PlaygroundBodySettlingRotation: () => false,
    _isNekoIdleCat1PlaygroundBodyRestRotationPending: () => false,
    _resolveNekoIdleCat1PlaygroundBodyCollisions: () => false,
    _setNekoIdleCat1PlaygroundBodyPosition: () => {},
    _beginNekoIdleCat1PlaygroundCollisionDeformation: () => false,
    _getNekoIdleReturnAssetUrl: () => 'idle.gif',
    _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING: 0.992,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING: 0.988,
    _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION: 0.42,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION: 0.52,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC: 38,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC: 3,
  });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  const start = source.indexOf('function _stepNekoIdleCat1PlaygroundPhysics(');
  vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);

  const state = r.button.__nekoIdleCat1PlaygroundDropState;
  let sampleAt = 1000;
  const stepGroundedYarn = (frameMs) => {
    Object.assign(yarn, { x: 500, y: 850, vx: 100, vy: 0, grounded: true });
    state.frame = 0;
    state.lastTickAt = sampleAt;
    sampleAt += frameMs;
    r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, sampleAt);
    return yarn.vx;
  };

  assert.ok(Math.abs(stepGroundedYarn(1000 / 60) - 90) < 0.0001,
    'one 60Hz step keeps 0.90 of grounded yarn speed');
  assert.ok(Math.abs(cat.vx - 98.8) < 0.0001, 'cat keeps the existing ground damping');
  assert.ok(Math.abs(question.vx - 98.8) < 0.0001, 'question block keeps the existing ground damping');
  assert.ok(Math.abs(airborneYarn.vx - 99.2) < 0.0001, 'airborne yarn keeps the existing air damping');
  assert.ok(Math.abs(stepGroundedYarn(1000 / 30) - (100 * Math.pow(0.90, 2))) < 0.0001,
    'one 30Hz step matches two 60Hz damping intervals');
  assert.ok(Math.abs(stepGroundedYarn(1000 / 120) - (100 * Math.pow(0.90, 0.5))) < 0.0001,
    'one 120Hz step matches half a 60Hz damping interval');
});

test('circular rolling follows horizontal distance without leaking into stepped-rest bodies', () => {
  const r = runtime({ web: true });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  const start = source.indexOf('function _getNekoIdleCat1PlaygroundCircularRollingBehavior(');
  const end = source.indexOf('function _getNekoIdleCat1PlaygroundSteppedRestBehavior(', start);
  assert.notEqual(start, -1);
  assert.notEqual(end, -1);
  Object.assign(r.context, {
    _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx: () => ({ left: 10, top: 10, right: 10, bottom: 10 }),
  });
  vm.runInContext(source.slice(start, end), r.context);

  const yarn = {
    id: 'yarn', width: 100, height: 100, rotationEnabled: true, rotation: 0,
    grounded: true, dragging: false,
    rotationBehaviors: { circularRolling: { radiusScale: 1 }, steppedRest: null },
    rotationBehaviorState: { lastPositionX: 100, circularRollingContact: false },
  };
  assert.equal(r.context._stepNekoIdleCat1PlaygroundCircularRollingPosition(yarn, 120), false,
    'the first grounded sample establishes contact without inventing rotation');
  assert.equal(r.context._stepNekoIdleCat1PlaygroundCircularRollingPosition(yarn, 160), true);
  assert.ok(Math.abs(yarn.rotation - 1) < 0.0001,
    '40px of travel around a 40px visible radius rotates by one radian');
  r.context._stepNekoIdleCat1PlaygroundCircularRollingPosition(yarn, 120);
  assert.ok(Math.abs(yarn.rotation) < 0.0001, 'leftward travel reverses the same rotation');

  yarn.grounded = false;
  r.context._stepNekoIdleCat1PlaygroundCircularRollingPosition(yarn, 200);
  assert.ok(Math.abs(yarn.rotation) < 0.0001, 'airborne translation remains owned by free-spin rotation');
  assert.equal(yarn.rotationBehaviorState.circularRollingContact, false);

  const question = {
    id: 'question-block', width: 100, height: 100, rotationEnabled: true, rotation: 0.7,
    grounded: true, dragging: false,
    rotationBehaviors: { circularRolling: null, steppedRest: { stepRad: Math.PI / 2, offsetRad: 0 } },
    rotationBehaviorState: { lastPositionX: 100, circularRollingContact: false },
  };
  assert.equal(r.context._stepNekoIdleCat1PlaygroundCircularRollingPosition(question, 180), false);
  assert.equal(question.rotation, 0.7, 'the circle strategy does not mutate stepped-rest components');
});

test('yarn visible geometry drives floor contact and rolling without changing its body AABB', () => {
  const r = runtime({ web: true });
  installPlaygroundSetting(r);
  r.context._getNekoIdleCat1PlaygroundViewportBottomPx = () => 900;
  r.context._getNekoIdleCat1PlaygroundViewportTopPx = () => 0;
  r.context._getNekoIdleCat1PlaygroundViewportLeftPx = () => 0;
  r.context._getNekoIdleCat1PlaygroundViewportRightPx = () => 1200;
  const body = {
    id: 'yarn', x: 100, y: 0, width: 512, height: 512,
    visibleInsetRatios: { left: 62 / 512, top: 62 / 512, right: 62 / 512, bottom: 62 / 512 },
    bodyCollisionInsetRatios: { left: 20 / 512, top: 20 / 512, right: 20 / 512, bottom: 20 / 512 },
    rotationBehaviors: { circularRolling: { radiusScale: 1 } },
  };
  const collisionRect = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(body);
  assert.deepEqual({
    left: collisionRect.left, top: collisionRect.top,
    right: collisionRect.right, bottom: collisionRect.bottom,
  }, { left: 120, top: 20, right: 592, bottom: 492 });
  assert.equal(r.context._getNekoIdleCat1PlaygroundCircularRollingRadius(body), 194);
  r.context._updateNekoIdleCat1PlaygroundBodyBounds(body);
  assert.equal(body.floorY, 450);
  assert.equal(body.floorY + body.height - 62, 900,
    'the painted circle, not its transparent canvas, meets the floor');
});

test('Playground deformation profiles are opt-in, immutable, and rendered per body', () => {
  const r = runtime({ web: true });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  const normalizeStart = source.indexOf('function _normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile(');
  const normalizeEnd = source.indexOf('function _createNekoIdleCat1PlaygroundPhysicsBody(', normalizeStart);
  vm.runInContext(source.slice(normalizeStart, normalizeEnd), r.context);
  assert.equal(r.context._normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile(null), null);
  assert.equal(r.context._normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile({}), null);
  assert.equal(r.context._normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile({ strength: 0 }), null);
  const fullProfile = r.context._normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile({
    strength: 1, renderMode: 'legacy-child',
  });
  const subtleProfile = r.context._normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile({
    strength: 0.25, renderMode: 'self',
  });
  assert.equal(Object.isFrozen(fullProfile), true);
  assert.notEqual(fullProfile, subtleProfile);
  assert.deepEqual({ ...subtleProfile }, { strength: 0.25, renderMode: 'self' });

  const beginStart = source.indexOf('function _beginNekoIdleCat1PlaygroundCollisionDeformation(');
  const beginEnd = source.indexOf('function _stepNekoIdleCat1PlaygroundPhysics(', beginStart);
  const begins = [], renders = [];
  Object.assign(r.context, {
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_OWNER: 'idle-cat1-playground',
  });
  r.window.matchMedia = () => ({ matches: false });
  r.window.NekoCollisionDeformation = {
    beginCollisionDeformation(element, input) { begins.push([element, input]); return true; },
    renderCollisionDeformation(element, timestamp, reducedMotion, insets) {
      renders.push([element, timestamp, reducedMotion, insets]);
      return element.id === 'strong';
    },
  };
  vm.runInContext(source.slice(beginStart, beginEnd), r.context);
  const disabled = { id: 'default', dragging: false, collisionDeformationProfile: null };
  const strong = { id: 'cat', dragging: false, collisionDeformationProfile: fullProfile,
    collisionDeformationElement: { id: 'strong' }, visibleInsetRatios: { left: 0.1 } };
  const subtle = { id: 'future-yarn', dragging: false, collisionDeformationProfile: subtleProfile,
    collisionDeformationElement: { id: 'subtle' }, visibleInsetRatios: { left: 0.05 } };
  assert.equal(r.context._beginNekoIdleCat1PlaygroundCollisionDeformation(r.button, disabled, 'down', 600, 1000), false);
  assert.equal(r.context._beginNekoIdleCat1PlaygroundCollisionDeformation(r.button, strong, 'down', 600, 1000), true);
  assert.equal(r.context._beginNekoIdleCat1PlaygroundCollisionDeformation(r.button, subtle, 'up', 600, 1000), true);
  assert.deepEqual(begins.map(entry => entry[1].strength), [1, 0.25]);
  assert.deepEqual(begins.map(entry => entry[0].id), ['strong', 'subtle']);
  assert.equal(r.context._renderNekoIdleCat1PlaygroundCollisionDeformations({
    bodies: new Map([['default', disabled], ['strong', strong], ['subtle', subtle]]),
  }, 1100, false), true);
  assert.deepEqual(renders.map(entry => entry[0].id), ['strong', 'subtle']);
});

test('a body collision offers deformation to both bodies without an id gate', () => {
  const r = runtime({ web: true });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  const start = source.indexOf('function _resolveNekoIdleCat1PlaygroundBodyCollisionPair(');
  const end = source.indexOf('function _resolveNekoIdleCat1PlaygroundBodyCollisions(', start);
  const impacts = [];
  Object.assign(r.context, {
    _getNekoIdleCat1PlaygroundBodyCollisionRect: body => ({
      left: body.x, top: body.y, right: body.x + body.width, bottom: body.y + body.height,
      width: body.width, height: body.height,
    }),
    _normalizeNekoIdleCat1PlaygroundBodyMass: mass => mass,
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION: 0.48,
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC: 220,
    _beginNekoIdleCat1PlaygroundCollisionDeformation: (_button, body, direction, delta) => {
      impacts.push({ id: body.id, direction, delta });
    },
    _clampNekoIdleCat1PlaygroundBodyToBounds() {},
    _setNekoIdleCat1PlaygroundBodyPosition() {},
  });
  vm.runInContext(source.slice(start, end), r.context);
  const first = { id: 'future-round', x: 0, y: 0, width: 10, height: 10,
    vx: 100, vy: 0, mass: 1, inverseMass: 1, dragging: false };
  const second = { id: 'future-square', x: 8, y: 0, width: 10, height: 10,
    vx: -20, vy: 0, mass: 1, inverseMass: 1, dragging: false };
  assert.equal(r.context._resolveNekoIdleCat1PlaygroundBodyCollisionPair({
    button: r.button, lastTickAt: 1000,
  }, first, second), true);
  assert.deepEqual(impacts.map(impact => [impact.id, impact.direction]), [
    ['future-round', 'right'], ['future-square', 'left'],
  ]);
  assert.ok(impacts.every(impact => impact.delta > 0));
});

test('a sustained body contact reports one impact until the bodies separate', () => {
  const r = runtime({ web: true });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  const start = source.indexOf('function _resolveNekoIdleCat1PlaygroundBodyCollisionPair(');
  const end = source.indexOf('function _getNekoIdleCat1PlaygroundThrowAngularVelocity(', start);
  const impacts = [];
  Object.assign(r.context, {
    _getNekoIdleCat1PlaygroundBodyCollisionRect: body => ({
      left: body.x, top: body.y, right: body.x + body.width, bottom: body.y + body.height,
      width: body.width, height: body.height,
    }),
    _normalizeNekoIdleCat1PlaygroundBodyMass: mass => mass,
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION: 0.48,
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC: 220,
    _beginNekoIdleCat1PlaygroundCollisionDeformation: (_button, body) => impacts.push(body.id),
    _clampNekoIdleCat1PlaygroundBodyToBounds() {},
    _setNekoIdleCat1PlaygroundBodyPosition() {},
  });
  vm.runInContext(source.slice(start, end), r.context);
  const lower = { id: 'lower', x: 0, y: 8, width: 10, height: 10,
    vx: 0, vy: 0, mass: 2, inverseMass: 0.5, dragging: false };
  const upper = { id: 'upper', x: 0, y: 0, width: 10, height: 10,
    vx: 0, vy: 44, mass: 0.65, inverseMass: 1 / 0.65, dragging: false };
  const state = { button: r.button, lastTickAt: 1000,
    bodies: new Map([['lower', lower], ['upper', upper]]), bodyCollisionContacts: new Set() };
  assert.equal(r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(state), true);
  assert.deepEqual(impacts, ['lower', 'upper']);
  Object.assign(lower, { x: 0, y: 8, vy: 0 });
  Object.assign(upper, { x: 0, y: 0, vy: 44 });
  assert.equal(r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(state), true);
  assert.deepEqual(impacts, ['lower', 'upper'], 'support impulses do not restart deformation every frame');
  upper.y = -20;
  assert.equal(r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(state), false);
  upper.y = 0;
  assert.equal(r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(state), true);
  assert.deepEqual(impacts, ['lower', 'upper', 'lower', 'upper']);
});

test('Playground yarn visual owns rotation and deformation while the positioning host stays inert', () => {
  const r = runtime({ web: true });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  const visualStart = source.indexOf('function _prepareNekoIdleCat1PlaygroundDomYarnVisual(');
  const visualEnd = source.indexOf('function _appendNekoIdleCat1PlaygroundRealImage(', visualStart);
  const attachStart = source.indexOf('function _attachNekoIdleCat1PlaygroundYarnBody(');
  const attachEnd = source.indexOf('function _registerNekoIdleCat1PlaygroundPhysicsBodies(', attachStart);
  const rotationStart = source.indexOf('function _applyNekoIdleCat1PlaygroundBodyRotation(');
  const rotationEnd = source.indexOf('function _updateNekoIdleCat1PlaygroundBodyBounds(', rotationStart);
  const attributes = new Map([
    ['src', '/static/assets/neko-idle/chat-minimized-yarn-ball-116.png'],
    ['srcset', 'normal-116.png 1x, normal-232.png 2x'],
  ]);
  const image = {
    style: { transform: 'scale(1)', transformOrigin: '40% 50%', willChange: 'auto' },
    hasAttribute: name => attributes.has(name),
    getAttribute: name => attributes.has(name) ? attributes.get(name) : null,
    setAttribute: (name, value) => attributes.set(name, String(value)),
    removeAttribute: name => attributes.delete(name),
    set src(value) { attributes.set('src', String(value)); },
    get src() { return attributes.get('src'); },
  };
  const shell = { style: {}, querySelector: selector => selector === '.react-chat-minimized-icon' ? image : null };
  vm.runInContext(source.slice(visualStart, visualEnd), r.context);
  vm.runInContext(source.slice(attachStart, attachEnd), r.context);
  vm.runInContext(source.slice(rotationStart, rotationEnd), r.context);

  const visual = r.context._prepareNekoIdleCat1PlaygroundDomYarnVisual(shell);
  assert.equal(attributes.get('src'), '/static/assets/neko-idle/chat-minimized-yarn-ball-116.png');
  assert.equal(attributes.get('srcset'), 'normal-116.png 1x, normal-232.png 2x');
  assert.equal(image.style.willChange, 'transform');
  r.context._applyNekoIdleCat1PlaygroundBodyRotation({
    desktop: true, element: shell, rotationElement: image, rotationEnabled: true, rotation: 1.25,
  });
  assert.equal(image.style.transform, 'rotate(1.25rad)');
  assert.equal(shell.style.transform, undefined, 'desktop and DOM positioning hosts are not rotated');

  const bodyOptions = {};
  const state = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, yarnEnabled: true, yarnGeneration: 0,
    bodies: new Map(), targetMode: 'none', pointerHandlers: [],
  };
  r.context._prepareNekoIdleCat1PlaygroundDomYarnVisual = () => visual;
  r.context._createNekoIdleCat1PlaygroundPhysicsBody = (_id, _element, options) => {
    Object.assign(bodyOptions, options);
    return { id: 'yarn' };
  };
  r.context._activateNekoIdleCat1PlaygroundBodyCollisionDeformation = () => true;
  r.context._clearNekoIdleCat1PlaygroundPointerListeners = () => {};
  r.context._installNekoIdleCat1PlaygroundPointerListeners = () => {};
  r.context._startNekoIdleCat1PlaygroundPhysics = () => {};
  Object.assign(r.context, {
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS: 1,
    _readNekoIdleCat1PlaygroundYarnMass: () => 1,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ: 0.9,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS: {},
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS: {},
  });
  assert.equal(r.context._attachNekoIdleCat1PlaygroundYarnBody(r.button, {
    mode: 'dom', shell, rect: { left: 0, top: 0, width: 51, height: 51 },
  }), true);
  assert.equal(bodyOptions.rotationElement, image);
  assert.equal(bodyOptions.collisionDeformationElement, image);
  assert.notEqual(bodyOptions.collisionDeformationElement, shell);
  assert.equal(state.targetElement, shell, 'the shell remains the position and pointer owner');

  const desktopImage = { style: {} };
  const desktopMirror = { parentNode: { removeChild() {} } };
  const desktopState = r.button.__nekoIdleCat1PlaygroundDropState = {
    active: true, released: false, yarnEnabled: true, yarnGeneration: 0,
    bodies: new Map(), targetMode: 'none', pointerHandlers: [],
  };
  r.context._createNekoIdleCat1PlaygroundDesktopYarnMirror = () => ({
    element: desktopMirror, rotationElement: desktopImage,
  });
  assert.equal(r.context._attachNekoIdleCat1PlaygroundYarnBody(r.button, {
    mode: 'desktop',
    rect: { left: 10, top: 20, width: 76, height: 76 },
    screenRect: { left: 10, top: 20, width: 76, height: 76 },
  }), true);
  assert.equal(bodyOptions.rotationElement, desktopImage);
  assert.equal(bodyOptions.collisionDeformationElement, desktopImage);
  assert.notEqual(bodyOptions.collisionDeformationElement, desktopMirror);
  assert.equal(desktopState.targetElement, desktopMirror,
    'the desktop mirror remains the position and pointer owner');

  visual.cleanup();
  visual.cleanup();
  assert.equal(attributes.get('src'), '/static/assets/neko-idle/chat-minimized-yarn-ball-116.png');
  assert.equal(attributes.get('srcset'), 'normal-116.png 1x, normal-232.png 2x');
  assert.deepEqual(image.style, { transform: 'scale(1)', transformOrigin: '40% 50%', willChange: 'auto' });
});

test('the production playground loop delegates the contained cat and still simulates other bodies', () => {
  const r = runtime();
  const cat = { id: 'cat', element: r.container, x: 300, y: 200, vx: 0, vy: 0,
    grounded: false, width: 122, height: 122 };
  const yarn = { id: 'yarn', x: 450, y: 200, vx: 0, vy: 0, grounded: false, width: 50, height: 50 };
  r.button.__nekoIdleCat1PlaygroundDropState = { active: true, token: 1, phase: 'dropping',
    bodies: new Map([['cat', cat], ['yarn', yarn]]), gravityPxPerSecond2: 2600, maxDeltaMs: 50, lastTickAt: 1000 };
  Object.assign(r.context, {
    _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx: () => ({ left: 0, right: 0, bottom: 0 }),
    _getNekoIdleCat1PlaygroundViewportBottomPx: () => 900,
    _getNekoIdleCat1PlaygroundViewportTopPx: () => 0,
    _getNekoIdleCat1PlaygroundViewportLeftPx: () => 0,
    _getNekoIdleCat1PlaygroundViewportRightPx: () => r.window.innerWidth,
    _shouldNekoIdleCat1PlaygroundBodySettleRotation: () => false,
    _stepNekoIdleCat1PlaygroundBodyRotation: () => false,
    _stepNekoIdleCat1PlaygroundBodyRestRotation: () => false,
    _isNekoIdleCat1PlaygroundBodyRotating: () => false,
    _isNekoIdleCat1PlaygroundBodySettlingRotation: () => false,
    _isNekoIdleCat1PlaygroundBodyRestRotationPending: () => false,
    _resolveNekoIdleCat1PlaygroundBodyCollisions: () => false,
    _setNekoIdleCat1PlaygroundBodyPosition: () => {},
    _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING: 0.99,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING: 0.9,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC: 2,
  });
  const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
  for (const name of ['_beginNekoIdleCat1PlaygroundCollisionDeformation',
    '_stepNekoIdleCat1PlaygroundPhysics', '_updateNekoIdleCat1PlaygroundBodyBounds']) {
    const start = source.indexOf(`function ${name}(`);
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
  }
  r.sample();
  r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, 1016);
  assert.ok(cat.y > 200);
  assert.ok(Math.abs(cat.vy - 1440 * 0.016) < 0.001);
  assert.ok(Math.abs(yarn.vy - 2600 * 0.016) < 0.001);
  assert.equal(cat.floorY, r.state().bounds.bottom);
  assert.equal(yarn.floorY, 850);
  cat.dragging = true;
  r.context._updateNekoIdleCat1PlaygroundBodyBounds(cat);
  assert.equal(Math.abs(cat.wallLeft), 0, 'the pointer must be able to drag a cat out of its window');
  assert.equal(cat.floorY, 778);
  cat.dragging = false;
  r.frame(16);
  assert.ok(Math.abs(cat.vy - 1440 * 0.016) < 0.001, 'same RAF time must not integrate twice');
});

test('switching playground hulls creates no shake and losing the window resumes its own physics', () => {
  const r = runtime(); r.sample(); r.settle(); r.sample(); r.advance(16);
  const body = { id: 'cat', element: r.container, x: r.state().x, y: r.state().y,
    vx: 0, vy: 0, grounded: true,
    visibleInsetRatios: { left: 0.2, right: 0.18, top: 0, bottom: 0 } };
  r.button.__nekoIdleCat1PlaygroundDropState = { active: true, bodies: new Map([['cat', body]]) };
  r.sample(); assert.equal(body.vy, 0, 'a different sprite hull is not a moving wall');
  let wakes = 0;
  r.context._startNekoIdleCat1PlaygroundPhysics = () => { wakes++; };
  r.sample(null);
  assert.equal(r.state().phase, 'idle');
  assert.equal(body.grounded, false);
  assert.equal(wakes, 1);
});

test('reduced motion keeps gravity while removing bounce deformation and rebound', () => {
  const r = runtime({ reduceMotion: true }); r.sample();
  for (let i = 0; i < 600 && r.resources().frames; i++) {
    r.frame(); assert.ok(r.state().vy >= 0);
    assert.equal(r.button.classList.contains('is-neko-collision-deforming'), false);
    assert.equal(r.button.style.getPropertyValue('--neko-collision-scale-y'), '');
  }
  assert.equal(r.state().phase, 'resting');
});

test('enabling reduced motion during gravity clears deformation and prevents later rebound', () => {
  const settings = { reduceMotion: false };
  const r = runtime(settings);
  r.sample();
  r.window.NekoCollisionDeformation.beginCollisionDeformation(r.button, {
    owner: 'desktop-window-gravity', direction: 'down', impactVelocityChange: 600, startedAt: 1000,
  });
  assert.equal(r.button.classList.contains('is-neko-collision-deforming'), true);

  settings.reduceMotion = true;
  for (let i = 0; i < 600 && r.resources().frames; i++) {
    r.frame();
    assert.ok(r.state().vy >= 0);
    assert.equal(r.button.classList.contains('is-neko-collision-deforming'), false);
  }
  assert.equal(r.state().phase, 'resting');
});

test('busy sensing retains the owned scene through a container size mutation', () => {
  const r = runtime();
  r.sample(); r.settle();
  const before = r.state();
  r.rawSample(undefined, { status: 'pending', reason: 'busy' });
  const readRect = r.container.getBoundingClientRect.bind(r.container);
  r.container.getBoundingClientRect = () => ({ ...readRect(), width: 140, height: 140 });
  assert.doesNotThrow(() => r.mutate());
  assert.equal(r.state().windowKey, before.windowKey, 'busy does not mean the owned window closed');
  assert.equal(r.state().phase, 'resting');
  assert.ok(r.state().bounds.bottom < 900 - 140, 'resized hull retains the window floor');
});

test('minimizing the window a resting cat entered drops it to the desktop floor', () => {
  const r = runtime();
  const body = attachPlaygroundBody(r);
  r.sample();
  r.settle();
  assert.equal(r.state().phase, 'resting');
  const restedY = r.state().y;
  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  r.settle();
  assert.equal(r.state().phase, 'idle');
  assert.equal(r.window.NekoDesktopWindowGravity.isActive(r.button), false);
  assert.ok(body.y > restedY, 'the cat leaves the vanished window floor');
  assert.ok(Math.abs(body.y + 122 * (1 - 19 / 512) - 900) < 0.01);
});

test('Playground window closure ends at the desktop floor and cannot admit a later scene', () => {
  const r = runtime();
  attachPlaygroundBody(r);
  r.sample();
  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  r.settle();
  assert.equal(r.state().phase, 'idle');
  assert.equal(r.window.NekoDesktopWindowGravity.isActive(r.button), false);
  assert.equal(r.resources().observers, 0);
  const window = sceneWindow('later', { x: 0, y: 0, width: 1200, height: 900 });
  r.rawSample(window.rect, { windows: [window] });
  r.frame();
  assert.equal(r.state().phase, 'idle', 'scene alone cannot restart the ended owner');
});

test('closing the last window keeps the work-area ceiling and side edges', () => {
  const r = runtime();
  attachPlaygroundBody(r, {
    width: 122, height: 122, vy: -400,
    visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
  });
  r.context._getNekoIdleCat1PlaygroundViewportTopPx = () => 48;
  r.context._getNekoIdleCat1PlaygroundViewportBottomPx = () => 860;
  r.context._getNekoIdleCat1PlaygroundViewportLeftPx = () => 12;
  r.context._getNekoIdleCat1PlaygroundViewportRightPx = () => 1100;
  r.sample();
  r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
  assert.equal(r.state().bounds.top, 48);
  assert.equal(r.state().bounds.left, 12);
  assert.equal(r.state().bounds.right, 1100 - 122);
  assert.equal(r.state().bounds.bottom, 860 - 122);
});

test('a lateral work-area clamp drops a cat that lost its window edge', () => {
  function reclamped(windowRect, startX, left) {
    const r = runtime();
    const body = attachPlaygroundBody(r, {
      x: startX, y: 278, vx: 0, vy: 0, grounded: true, floorY: 778,
      width: 122, height: 122,
      visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
    });
    r.rawSample(windowRect, { windows: [sceneWindow(1, windowRect)] });
    Object.assign(r.context, {
      _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx: () => ({ left: 0, right: 0, top: 0, bottom: 0 }),
      _getNekoIdleCat1PlaygroundViewportBottomPx: () => 900,
      _getNekoIdleCat1PlaygroundViewportTopPx: () => 0,
      _getNekoIdleCat1PlaygroundViewportLeftPx: () => left,
      _getNekoIdleCat1PlaygroundViewportRightPx: () => r.window.innerWidth,
      _setNekoIdleCat1PlaygroundBodyPosition: () => {},
    });
    const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
    for (const name of ['_updateNekoIdleCat1PlaygroundBodyBounds', '_reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange']) {
      const start = source.indexOf(`function ${name}(`);
      vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
    }
    r.context._reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange(body);
    return body;
  }
  const dropped = reclamped({ x: 200, y: 400, width: 150, height: 80 }, 200, 400);
  assert.equal(dropped.x, 400);
  assert.equal(dropped.y, 278);
  assert.equal(dropped.grounded, false);
  const held = reclamped({ x: 0, y: 400, width: 1200, height: 80 }, 0, 20);
  assert.equal(held.x, 20);
  assert.equal(held.grounded, true);
});

test('Playground closure lands at its work-area floor without a jump on handoff', () => {
  for (const floorHeight of [860, 780]) {
    const r = runtime();
    const body = attachPlaygroundBody(r, {
      width: 122, height: 122, visibleInsetRatios: { left: 0, top: 0, right: 0, bottom: 0 },
    });
    r.context._getNekoIdleCat1PlaygroundViewportBottomPx = () => floorHeight;
    r.context._getNekoIdleCat1PlaygroundViewportTopPx = () => 0;
    r.context._getNekoIdleCat1PlaygroundViewportLeftPx = () => 0;
    r.context._getNekoIdleCat1PlaygroundViewportRightPx = () => r.window.innerWidth;
    r.context._getNekoIdleCat1PlaygroundBodyVisibleInsetsPx = () => ({ left: 0, right: 0, bottom: 0 });
    const source = fs.readFileSync(path.join(avatar, 'idle-playground.js'), 'utf8');
    for (const name of ['_updateNekoIdleCat1PlaygroundBodyBounds', '_clampNekoIdleCat1PlaygroundBodyToBounds']) {
      const start = source.indexOf(`function ${name}(`);
      vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), r.context);
    }
    r.sample();
    r.rawSample(undefined, { status: 'unavailable', reason: 'no-window' });
    assert.equal(r.state().bounds.bottom, floorHeight - body.height);
    r.settle();
    assert.equal(r.state().phase, 'idle');
    assert.equal(body.y, floorHeight - body.height, 'landing stays above the reserved taskbar');
    const landedY = body.y;
    r.context._clampNekoIdleCat1PlaygroundBodyToBounds(body);
    assert.equal(body.y, landedY, 'Playground handoff must not teleport the body upward');
  }
});

test('Windows cats outside Playground retain one native mouse or touch drag owner', () => {
  for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) for (const input of ['mouse', 'touch']) {
    const r = runtime({ model });
    r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
    const native = installDragProducer(r, 'native');
    const dom = installDragProducer(r, model, { fromCreation: true });
    r.context.document.createElement = () => ({});
    r.emit('neko:idle-cat1-playground-state', { active: false });
    let nativeStarts = 0, dragStarts = 0;
    r.window.nekoPetDrag.start = () => { nativeStarts++; return true; };
    r.window.addEventListener('neko:return-ball-manual-move', event => {
      if (event.detail.reason === 'return-ball-drag-start') dragStarts++;
    });
    const event = input === 'mouse' ? native.down(360, 260) : native.touchDown(360, 260);
    if (!event.stopped) {
      if (input === 'mouse') dom.down(360, 260); else dom.touchDown(360, 260, event);
    }
    assert.equal(event.stopped, true, `${model}/${input}: native capture keeps ownership`);
    assert.equal(nativeStarts, 1, `${model}/${input}: native carrier must move`);
    assert.equal(dragStarts, 1, `${model}/${input}: DOM must not duplicate the drag`);
  }
});

test('active cat visits leave mouse and touch dragging to the local cat DOM owner', () => {
  for (const source of ['api', 'body-class']) for (const input of ['mouse', 'touch']) {
    const r = runtime({ model: 'live2d' });
    r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'darwin' };
    if (source === 'api') r.window.nekoVisitCatScene = { isActive: () => true };
    const native = installDragProducer(r, 'native');
    if (source === 'body-class') {
      r.context.document.body.classList = {
        contains: (name) => name === 'neko-visit-cat-scene-active',
      };
    }
    const dom = installDragProducer(r, 'live2d', { fromCreation: true });
    r.context.document.createElement = () => ({});
    let nativeStarts = 0;
    r.window.nekoPetDrag.start = () => { nativeStarts++; return true; };

    const event = input === 'mouse' ? native.down(360, 260) : native.touchDown(360, 260);
    assert.equal(event.stopped, undefined, `${source}/${input}: native capture must not stop the DOM owner`);
    assert.equal(event.defaultPrevented, undefined, `${source}/${input}: native capture must not prevent the DOM owner`);
    assert.equal(nativeStarts, 0, `${source}/${input}: the shared Pet carrier must not shrink`);
    assert.equal(r.context.document.body.dataset.nekoBallDrag, undefined);

    if (input === 'mouse') {
      dom.down(360, 260);
      r.advance(20); dom.move(390, 240); dom.up();
    } else {
      dom.touchDown(360, 260, event);
      r.advance(20); dom.touchMove(390, 240); dom.touchUp();
    }
    r.frame(16); r.frame(16);
    assert.equal(r.container.getAttribute('data-dragging'), 'false', `${source}/${input}: DOM drag still completes`);
  }
});

test('Windows ball mouse capture stops propagation before the DOM drag owner can start', () => {
  for (const model of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
    const r = runtime({ model });
    r.window.__NEKO_DESKTOP_RUNTIME__ = { platform: 'win32' };
    r.setAppearance('ball');
    const native = installDragProducer(r, 'native');
    const dom = installDragProducer(r, model, { fromCreation: true });
    let starts = 0;
    r.context.document.createElement = () => ({});
    r.window.addEventListener('neko:return-ball-manual-move', event => {
      if (event.detail.reason === 'return-ball-drag-start') starts++;
    });
    const event = native.down(360, 260);
    if (!event.stopped) dom.down(360, 260);
    assert.equal(event.stopped, true, `${model}: native capture must stop bubbling`);
    assert.equal(starts, 1, `${model}: one pointer must have one drag owner`);
  }
});

test('unload releases observers, frames and subscriptions; Web creates no gravity runner', () => {
  const r = runtime(); r.sample(); r.emit('pagehide');
  assert.equal(r.window.NekoDesktopWindowGravity, undefined);
  assert.deepEqual(r.resources(), { frames: 0, observers: 0, subscribers: 0 });
  const web = runtime({ web: true });
  assert.equal(web.window.NekoDesktopWindowGravity, undefined);
  assert.deepEqual(web.resources(), { frames: 0, observers: 0, subscribers: 0 });
});

test('owned play action transition falls back to default play asset before assetUrl is written', () => {
  const r = runtime({ web: true });
  const { actions } = installSharedCatPresentation(r);
  attachPlaygroundBody(r, { width: 122, height: 122, grounded: true });
  actions.play = true;
  r.button.__nekoIdleCat1PlayActionState = { active: true };
  r.art.__nekoIdleTransitionTo = r.context._buildNekoIdleAnimationRestartUrl('play.gif', 1);
  assert.equal(
    r.context._isNekoIdleCat1PlaygroundCatPresentationStable(r.button, { allowOwnedActionTransition: true }),
    true
  );

  r.button.__nekoIdleCat1PlayActionState.assetUrl = 'play_sad.gif';
  assert.equal(
    r.context._isNekoIdleCat1PlaygroundCatPresentationStable(r.button, { allowOwnedActionTransition: true }),
    false
  );
  r.art.__nekoIdleTransitionTo = r.context._buildNekoIdleAnimationRestartUrl('play_sad.gif', 2);
  assert.equal(
    r.context._isNekoIdleCat1PlaygroundCatPresentationStable(r.button, { allowOwnedActionTransition: true }),
    true
  );
});
