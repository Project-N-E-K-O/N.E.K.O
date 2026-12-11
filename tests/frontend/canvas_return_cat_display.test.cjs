const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const sharedSource = fs.readFileSync(path.join(root, 'static/avatar/avatar-ui-buttons/methods-return.js'), 'utf8');
function between(source, start, end) {
  const from = source.indexOf(start), to = source.indexOf(end, from);
  assert.ok(from >= 0 && to > from);
  return source.slice(from, to);
}
function harness(model, moveResult = { success: true, windowBounds: { x: 1200, y: 0, width: 1600, height: 900 } }) {
  const containerEvents = new Map(), documentEvents = new Map(), frames = new Map(), events = [], moves = [];
  const attrs = new Map(), timers = new Map();
  let sequence = 0;
  const button = { style: {}, classList: new Set() };
  const container = {
    isConnected: true, offsetWidth: 64, offsetHeight: 64,
    style: { left: '100px', top: '200px', width: '64px', height: '64px', visibility: 'visible', opacity: '1' },
    classList: new Set(), contains: () => true, querySelector: () => button,
    addEventListener: (name, callback) => containerEvents.set(name, callback),
    getAttribute: name => attrs.get(name) || null,
    setAttribute: (name, value) => attrs.set(name, value), removeAttribute: name => attrs.delete(name),
    getBoundingClientRect() { return { left: parseFloat(this.style.left), top: parseFloat(this.style.top), width: 64, height: 64 }; },
  };
  const window = { __nekoCanvasActive: true, innerWidth: 1200, innerHeight: 900, screenX: 0, screenY: 0,
    electronScreen: { moveWindowToDisplay: async (x, y) => { moves.push([x, y]); return await moveResult; } },
    dispatchEvent(event) { if (event.type === 'neko:return-ball-manual-move') events.push(event.detail); },
    addEventListener() {}, removeEventListener() {} };
  const context = vm.createContext({
    window, console, Math, Date, Object, AvatarButtonMixin: { methods: {} }, VRMManager: function () {},
    document: { documentElement: { classList: new Set() },
      addEventListener: (name, callback) => documentEvents.set(name, callback), removeEventListener() {} },
    requestAnimationFrame: callback => { const id = ++sequence; frames.set(id, callback); return id; },
    cancelAnimationFrame: id => frames.delete(id),
    setTimeout: (callback, delay) => { const id = ++sequence; timers.set(id, { callback, delay }); return id; }, clearTimeout: id => timers.delete(id),
    CustomEvent: function (type, init) { this.type = type; this.detail = init.detail; },
    _getNekoIdleReturnButtonFromContainer: () => button,
    _isNekoIdleCat1PlaygroundEntryOrDropActive: () => false,
    _isNekoIdleCat1EdgePeekActive: () => false, _isNekoIdleThoughtBubbleEventHit: () => false,
    _getNekoDesktopVirtualViewportSize: () => ({ width: window.innerWidth, height: window.innerHeight }),
    _restoreNekoIdleCat1EdgePeekBeforeDrag() {}, _applyNekoIdleCat1EdgePeekAfterDrag() {},
    _dispatchNekoIdleReturnBallManualMove: (_container, reason, detail) => events.push({ reason, ...detail }),
  });
  const playground = fs.readFileSync(path.join(root, 'static/avatar/avatar-ui-buttons/idle-playground.js'), 'utf8');
  vm.runInContext(between(playground, 'function _isNekoIdleReturnCatDragMovement(', 'function _dispatchNekoIdleCat1PlaygroundCatDragFact('), context);
  vm.runInContext(sharedSource, context);
  const manager = new context.VRMManager();
  context.AvatarButtonMixin.methods.returnButton(context.VRMManager.prototype, model, {});
  if (model === 'vrm') {
    const source = fs.readFileSync(path.join(root, 'static/vrm/vrm-ui-buttons.js'), 'utf8');
    vm.runInContext(between(source, 'VRMManager.prototype._setupReturnButtonDrag = function', '/**\n * 添加"请她回来"按钮的呼吸灯动画效果'), context);
  }
  manager._setupReturnButtonDrag(container);
  const pointer = (x, y, button = 0) => ({ clientX: x, clientY: y, screenX: x, screenY: y, button, buttons: 1,
    target: container, preventDefault() {}, stopImmediatePropagation() {}, stopPropagation() {} });
  const flush = async () => {
    for (let i = 0; i < 12; i++) {
      const pending = [...frames.values()]; frames.clear(); pending.forEach(callback => callback());
      await Promise.resolve();
    }
  };
  return { window, manager, container, events, moves, context, flush,
    timeouts: delay => { for (const [id, timer] of [...timers]) if (timer.delay === delay) { timers.delete(id); timer.callback(); } },
    down: (x = 120, y = 220, button = 0) => containerEvents.get('mousedown')(pointer(x, y, button)),
    move: (x = 1300, y = 280) => documentEvents.get('mousemove')(pointer(x, y)),
    up: (x = 1450, y = 350) => documentEvents.get('mouseup')(pointer(x, y)),
    touchDown: () => containerEvents.get('touchstart')({ ...pointer(120, 220), touches: [pointer(120, 220)] }),
    touchMove: () => documentEvents.get('touchmove')({ ...pointer(1300, 280), touches: [pointer(1300, 280)] }),
    touchUp: () => documentEvents.get('touchend')({ changedTouches: [pointer(1450, 350)] }),
    cancel: () => documentEvents.get('touchcancel')(),
  };
}

for (const model of ['shared', 'vrm']) {
  test(`${model} reports a nonzero drag from the old viewport edge across displays`, async () => {
    const h = harness(model);
    h.container.style.left = '1136px'; h.container.style.top = '200px';
    h.down(1156, 220); h.move(1450, 220); await h.flush(); h.up(1450, 220); await h.flush();
    const end = h.events.find(event => event.reason === 'return-ball-drag-end');
    assert.equal(h.container.style.left, '230px');
    for (const key of ['movedDistancePx', 'displacementPx', 'pathDistancePx']) assert.equal(end[key], 294, key);
  });
  for (const input of ['mouse', 'touch']) test(`${model} canvas return-cat uses the real ${input} release point and preserves size/global saved position`, async () => {
    const h = harness(model);
    if (input === 'mouse') { h.down(); h.move(); } else { h.touchDown(); h.touchMove(); }
    await h.flush();
    assert.equal(h.moves.length, 0, 'movement alone cannot move the host');
    const motion = h.events.find(event => event.reason === 'return-ball-drag-motion');
    assert.equal(motion.screenX, 1168, 'desktop-state consumers receive the visible ball center, not the grab point');
    assert.equal(motion.screenY, 292);
    if (input === 'mouse') h.up(); else h.touchUp();
    await h.flush();
    assert.deepEqual(h.moves, [[1450, 350]], 'the release point differs from both last motion and old-screen clamp');
    assert.equal(h.container.style.left, '230px');
    assert.equal(h.container.style.top, '330px');
    assert.equal(h.container.style.width, '64px');
    assert.equal(h.container.style.height, '64px');
    assert.equal(h.container.style.visibility, 'visible');
    const ends = h.events.filter(event => event.reason === 'return-ball-drag-end');
    assert.equal(ends.length, 1);
    assert.deepEqual(JSON.parse(JSON.stringify(ends[0].screenRect)), { left: 1430, top: 330, width: 64, height: 64, right: 1494, bottom: 394 });
  });
  for (const reason of ['dialog-busy', 'failed']) test(`${model} keeps a valid old-screen pose when native display switching reports ${reason}`, async () => {
    const h = harness(model, { success: false, error: reason });
    h.down(); h.move(); await h.flush(); h.up(); await h.flush();
    assert.deepEqual(h.moves, [[1450, 350]]);
    assert.equal(h.container.style.left, '1136px');
    assert.equal(h.container.style.top, '260px');
    assert.equal(h.events.find(event => event.reason === 'return-ball-drag-end').screenRect, undefined);
    assert.equal(h.container.style.opacity, '1');
  });
  test(`${model} preserves right-button, click, cancellation and inactive-mode boundaries`, async () => {
    const h = harness(model);
    h.down(120, 220, 2); h.up(); await h.flush();
    h.down(); h.up(); await h.flush();
    h.down(); h.move(); h.cancel(); await h.flush();
    h.window.__nekoCanvasActive = false;
    h.down(); h.move(); h.up(); await h.flush();
    assert.equal(h.moves.length, 0);
  });
  test(`${model} invalidates a pending native release on teardown and suppresses a duplicate start during settlement`, async () => {
    let resolve;
    const native = new Promise(done => { resolve = done; });
    const h = harness(model, native);
    h.down(); h.move(); await h.flush(); h.up(); await h.flush();
    assert.equal(h.moves.length, 1);
    h.down();
    assert.equal(h.events.filter(event => event.reason === 'return-ball-drag-start').length, 1);
    h.manager._returnButtonDragHandlers.cleanup();
    resolve({ success: true, windowBounds: { x: 1200, y: 0, width: 1600, height: 900 } });
    await h.flush();
    assert.equal(h.container.style.left, '1136px');
    assert.equal(h.events.filter(event => event.reason === 'return-ball-drag-end').length, 0);
  });
}

test('the existing return-ball save bridge forwards a committed global screenRect', () => {
  const calls = [];
  const context = vm.createContext({ I: { scheduleIdleReturnBallDesktopBridge: (...args) => calls.push(args) } });
  const source = fs.readFileSync(path.join(root, 'static/app/app-ui/return-transitions.js'), 'utf8');
  vm.runInContext(between(source, 'function syncIdleReturnBallDesktopStateFromManualMove(', "    window.addEventListener('neko:return-ball-manual-move'"), context);
  const container = {}, screenRect = { left: 1430, top: 330, width: 64, height: 64 };
  context.syncIdleReturnBallDesktopStateFromManualMove({ container, screenRect, reason: 'return-ball-drag-end' });
  assert.deepEqual(calls, [['return-ball-drag-end', container, screenRect]]);
});

test('shared cross-display reprojection cannot turn a real move into zero local displacement', async () => {
  const h = harness('shared');
  h.down(); h.move(); await h.flush(); h.up(1320, 220); await h.flush();
  assert.equal(h.container.style.left, '100px');
  assert.equal(h.container.style.top, '200px');
  assert.ok(h.events.find(event => event.reason === 'return-ball-drag-end').movedDistancePx > 5);
});

test('shared drag: an older release timer cannot clear a newer drag click suppression', async () => {
  const h = harness('shared');
  h.window.__nekoCanvasActive = false;
  h.down(); h.move(300, 260); await h.flush(); h.up(300, 260); await h.flush();
  assert.equal(h.container.getAttribute('data-neko-return-click-suppressed'), 'true');
  h.down(320, 280);
  h.timeouts(120);
  assert.equal(h.container.getAttribute('data-neko-return-click-suppressed'), 'true');
  h.move(400, 300); await h.flush(); h.up(400, 300); await h.flush();
  h.timeouts(120);
  assert.equal(h.container.getAttribute('data-neko-return-click-suppressed'), null);
});

test('VRM keeps the real pointer release time while native switching is pending', async () => {
  let resolve;
  const h = harness('vrm', new Promise(done => { resolve = done; }));
  h.down(); h.move(); await h.flush(); h.up(); await h.flush();
  const releaseWindowEnd = Date.now();
  await new Promise(done => setTimeout(done, 15));
  resolve({ success: true, windowBounds: { x: 1200, y: 0, width: 1600, height: 900 } });
  await h.flush();
  assert.ok(h.events.find(event => event.reason === 'return-ball-drag-end').releasedAt <= releaseWindowEnd);
});

test('VRM holds click suppression throughout a slow native settlement and invalidates old release timers', async () => {
  let resolve;
  const h = harness('vrm', new Promise(done => { resolve = done; }));
  h.down(); h.move(); await h.flush(); h.up(); await h.flush();
  h.timeouts(120);
  assert.equal(h.container.getAttribute('data-neko-return-click-suppressed'), 'true');
  h.down(); h.up(); await h.flush();
  assert.equal(h.events.filter(event => event.reason === 'return-ball-drag-start').length, 1);
  resolve({ success: true, windowBounds: { x: 1200, y: 0, width: 1600, height: 900 } });
  await h.flush();
  h.down(250, 350); h.move(300, 350); await h.flush();
  h.timeouts(120);
  assert.equal(h.container.getAttribute('data-dragging'), 'true');
  h.up(300, 350); await h.flush();
  assert.equal(h.container.getAttribute('data-neko-return-click-suppressed'), 'true');
  h.timeouts(120);
  assert.equal(h.container.getAttribute('data-neko-return-click-suppressed'), null);
});
