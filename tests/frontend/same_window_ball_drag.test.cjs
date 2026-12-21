'use strict';

// 同窗（桌面版把聊天页叠在宿主窗上）时拖收起的球：同一块屏里由本页按屏幕坐标挪视图；
// 光标离开视图所在那块屏（拖过屏）时才交给桌面端读光标挪，视图换到那块屏的宿主窗。

const assert = require('node:assert/strict');
const { readMigratedPartSource, runMigratedPartInContext, transpileTsSource } = require('../../static/app-part-test-utils.cjs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..', '..');
const source = readMigratedPartSource('static/app/app-react-chat-window/resize-drag-and-api.js', { repoRoot: root });

function slice(name) {
  const start = source.indexOf(`    function ${name}(`);
  assert.ok(start >= 0, `missing ${name}`);
  const end = source.indexOf('\n    }\n', start);
  assert.ok(end > start, `missing end of ${name}`);
  return transpileTsSource(source.slice(start, end + 6), 'resize-drag-and-api.ts');
}

function harness(options = {}) {
  const calls = [];
  let view = options.view ? { ...options.view } : { x: 1700, y: 600, width: 88, height: 88 };
  const workArea = options.workArea ? { ...options.workArea } : { x: 0, y: 0, width: 1920, height: 1040 };
  const zoomFactor = options.zoomFactor ?? 1;
  let hostDragActive = Boolean(options.hostDragActive);
  const api = {
    getBounds: () => ({ ...view }),
    // 游戏模式下宿主窗是跟着视图走的小窗，只有视图那么大。
    getHostBounds: () => (options.followingHost ? { ...view } : { x: 0, y: 0, width: workArea.width, height: workArea.height + 40 }),
    getWorkArea: () => ({ ...workArea }),
    setBounds(next) { calls.push(['setBounds', next]); view = { ...view, x: next.x, y: next.y }; return { ...view }; },
    beginHostDrag(opts) { calls.push(['beginHostDrag', opts]); return true; },
    moveHostDrag(opts) { calls.push(['moveHostDrag', opts]); },
  };
  const shell = {
    classList: { add() {}, remove() {} },
    getBoundingClientRect: () => ({ left: 15, top: 15, width: 58, height: 58 }),
  };
  const I = {
    stopDrag(opts) { calls.push(['stopDrag', { ...opts }]); },
    minimized: true,
    getShell: () => shell,
    isYuiGuideDragLocked: () => false,
    getCurrentChatSurfaceMode: () => 'minimized',
    usesPageMinimizedBall: () => true,
    getSameWindowChatApi: () => api,
    isHostDragActive: () => hostDragActive || Boolean(I.dragState && I.dragState.hostDrag),
  };
  if (options.useSurfaceGeometry) {
    I.getSurfaceGeometry = () => ({
      bounds: { ...view },
      workArea: { ...workArea },
      hostBounds: api.getHostBounds(),
      zoomFactor,
      hostKind: 'pet',
    });
  }
  const context = vm.createContext({
    I,
    window: { dispatchEvent: () => true, __nekoIdleChatLifecycleSequence: 1 },
    document: { body: { classList: { add() {}, remove() {} } } },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    CLICK_THRESHOLD: 5,
    Date,
    Math,
    Number,
  });
  // The drag functions below run outside the module that imports these guards.
  const { requireBinding, requireHostFields } = runMigratedPartInContext(
    'frontend/app-shell/src/chat-host/context.ts', context, { repoRoot: root },
  );
  Object.assign(context, { requireBinding, requireHostFields });
  for (const name of ['getCurrentIdleChatLifecycleSequence', 'dispatchMinimizedYarnDragPhase',
    'isPointerOffSameWindowHost', 'startDrag', 'updateDrag', 'finishSameWindowHostDragRelease']) {
    vm.runInContext(slice(name), context);
  }
  return {
    I,
    calls,
    setHostDragActive: (value) => { hostDragActive = Boolean(value); },
    start: (clientX, clientY) => vm.runInContext('startDrag', context)(clientX, clientY, { screenX: view.x + clientX, screenY: view.y + clientY }),
    move: (clientX, clientY, screenX, screenY) => vm.runInContext('updateDrag', context)(clientX, clientY, screenX, screenY),
    release: (detail) => vm.runInContext('finishSameWindowHostDragRelease', context)(detail),
  };
}

test('inside one screen the page moves the view itself', () => {
  const h = harness();
  h.start(44, 44);
  h.move(64, 44, 1764, 644);
  assert.deepEqual(h.calls.map(([name]) => name), ['setBounds']);
  assert.equal(h.calls[0][1].x, 1720);
  assert.equal(h.I.dragState.hostDrag, false);
});

test('when the pointer leaves the screen the drag is handed to the desktop side', () => {
  const h = harness();
  h.start(44, 44);
  // 视图已经挪到屏幕右边（1720 + 页面里的 220 = 1940，过了 1920），光标在另一块屏上。
  h.move(220, 44, 1940, 644);
  assert.deepEqual(h.calls.map(([name]) => name), ['beginHostDrag']);
  // 一起给出按下时抓在视图里的点，桌面端按「光标减抓点」放视图，球回到光标底下。
  assert.deepEqual({ ...h.calls[0][1] }, { clientX: 220, clientY: 44, touch: false, grabClientX: 44, grabClientY: 44 });
  assert.equal(h.I.dragState.hostDrag, true);
  // 之后本页不再自己挪视图。
  h.move(230, 44, 1950, 644);
  assert.deepEqual(h.calls.map(([name]) => name), ['beginHostDrag']);
});

test('a host window that only follows the view (game mode) does not count as leaving the screen', () => {
  const h = harness({ followingHost: true });
  h.start(44, 44);
  // 一帧挪了 60px，光标出了视图本身，但还在这块屏的工作区里：照常由本页挪。
  h.move(104, 44, 1804, 644);
  assert.deepEqual(h.calls.map(([name]) => name), ['setBounds']);
  assert.equal(h.I.dragState.hostDrag, false);
});

test('release after a host drag uses the real cursor point, or none at all', () => {
  const h = harness();
  h.start(44, 44);
  h.move(220, 44, 1940, 644);
  h.release({ clientX: 50, clientY: 40 });
  assert.deepEqual(h.calls.at(-1), ['stopDrag', { type: 'mouseup', button: 0, clientX: 50, clientY: 40 }]);

  // 桌面端没带回松手点：只收拖动，不按 mouseup 收尾（不会去重开悬停气泡）。
  const g = harness();
  g.start(44, 44);
  g.move(220, 44, 1940, 644);
  g.release({ bounds: { x: 2400, y: 300, width: 88, height: 88 } });
  assert.deepEqual(g.calls.at(-1), ['stopDrag', {}]);
});

test('getGeometry with zoomFactor 1.5 scales CSS pointer coords to DIP before host-boundary check', () => {
  // 1366x768 @ 150% DPI -> DIP workArea 911x512; view at DIP x=800, y=300.
  // CSS clientX=50 -> DIP 800 + 50 * 1.5 = 875 (< 911 -> stays on page).
  const staysInside = harness({
    useSurfaceGeometry: true,
    view: { x: 800, y: 300, width: 132, height: 132 },
    workArea: { x: 0, y: 0, width: 911, height: 480 },
    zoomFactor: 1.5,
  });
  staysInside.start(44, 44);
  staysInside.move(50, 44, 875, 366);
  assert.deepEqual(staysInside.calls.map(([name]) => name), ['setBounds']);
  assert.equal(staysInside.I.dragState.hostDrag, false);

  // Separate fixture starting at x=800 so without zoomFactor (800 + 100 = 900 < 911)
  // it would stay on page, while with zoomFactor 1.5 (800 + 100 * 1.5 = 950 >= 911)
  // it crosses the workArea edge and hands off to desktop host drag.
  const crossesWithZoom = harness({
    useSurfaceGeometry: true,
    view: { x: 800, y: 300, width: 132, height: 132 },
    workArea: { x: 0, y: 0, width: 911, height: 480 },
    zoomFactor: 1.5,
  });
  crossesWithZoom.start(44, 44);
  crossesWithZoom.move(100, 44, 950, 366);
  assert.deepEqual(crossesWithZoom.calls.map(([name]) => name), ['beginHostDrag']);
  assert.equal(crossesWithZoom.I.dragState.hostDrag, true);
});

test('V3-9 hostDragActive blocks page startDrag and updateDrag setBounds calls', () => {
  const blockedAtStart = harness({ useSurfaceGeometry: true, hostDragActive: true });
  blockedAtStart.start(44, 44);
  assert.equal(blockedAtStart.I.dragState, undefined);
  assert.deepEqual(blockedAtStart.calls, []);

  const blockedMidDrag = harness({ useSurfaceGeometry: true });
  blockedMidDrag.start(44, 44);
  blockedMidDrag.setHostDragActive(true);
  blockedMidDrag.move(64, 44, 1764, 644);
  assert.deepEqual(blockedMidDrag.calls, [], 'must not emit setBounds once authoritative hostDragActive becomes true');
});
