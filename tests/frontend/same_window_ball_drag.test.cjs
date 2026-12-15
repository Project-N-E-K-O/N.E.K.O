'use strict';

// 同窗（桌面版把聊天页叠在宿主窗上）时拖收起的球：同一块屏里由本页按屏幕坐标挪视图；
// 光标离开视图所在那块屏（拖过屏）时才交给桌面端读光标挪，视图换到那块屏的宿主窗。

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..', '..');
const source = fs.readFileSync(path.join(root, 'static/app/app-react-chat-window/resize-drag-and-api.js'), 'utf8');

function slice(name) {
  const start = source.indexOf(`    function ${name}(`);
  assert.ok(start >= 0, `missing ${name}`);
  const end = source.indexOf('\n    }\n', start);
  assert.ok(end > start, `missing end of ${name}`);
  return source.slice(start, end + 6);
}

function harness(options = {}) {
  const calls = [];
  let view = { x: 1700, y: 600, width: 88, height: 88 };
  const api = {
    getBounds: () => ({ ...view }),
    // 游戏模式下宿主窗是跟着视图走的小窗，只有视图那么大。
    getHostBounds: () => (options.followingHost ? { ...view } : { x: 0, y: 0, width: 1920, height: 1080 }),
    getWorkArea: () => ({ x: 0, y: 0, width: 1920, height: 1040 }),
    setBounds(next) { calls.push(['setBounds', next]); view = { ...view, x: next.x, y: next.y }; return { ...view }; },
    beginHostDrag(options) { calls.push(['beginHostDrag', options]); return true; },
    moveHostDrag(options) { calls.push(['moveHostDrag', options]); },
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
  };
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
  for (const name of ['getCurrentIdleChatLifecycleSequence', 'dispatchMinimizedYarnDragPhase',
    'isPointerOffSameWindowHost', 'startDrag', 'updateDrag', 'finishSameWindowHostDragRelease']) {
    vm.runInContext(slice(name), context);
  }
  return {
    I,
    calls,
    start: (clientX, clientY) => vm.runInContext('startDrag', context)(clientX, clientY, { screenX: 1700 + clientX, screenY: 600 + clientY }),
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
