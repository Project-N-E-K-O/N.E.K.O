const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const source = fs.readFileSync(
  path.resolve(__dirname, '../../static/app/app-websocket.js'), 'utf8'
);
const start = source.indexOf('window.prepareComputerUseCapture = function ()');
const end = source.indexOf('window.releaseComputerUseCapture = releaseComputerUseCapture;', start);
assert.ok(start >= 0 && end > start);
const prepareSource = source.slice(start, end);

function makeHarness(
  getDisplayMedia,
  owner = async () => ({ success: true }),
  { needsStream = true } = {},
) {
  let _computerUseStream = null;
  let _computerUseStreamPending = null;
  let _computerUseDisplayRequestPending = null;
  let _computerUseStreamGeneration = 0;
  let _computerUseStreamOwnerToken = null;
  let _computerUseCaptureFailure = '';
  const timers = [];
  const window = { screen: { isExtended: false } };
  const navigator = { mediaDevices: { getDisplayMedia } };
  const S = { selectedScreenSourceId: 'screen:1' };
  const provider = {
    computerUseNeedsStream: needsStream,
    captureComputerUseScreen() {},
    getComputerUseDisplayCount: async () => 1,
    setComputerUseStreamOwner: owner,
  };
  const resolveDesktopCaptureProvider = () => provider;
  const setTimeout = (callback) => { timers.push(callback); return timers.length; };
  const clearTimeout = () => {};
  const releaseComputerUseCapture = () => {};
  eval(prepareSource);
  return { window, timers };
}

function makeStream(onStop) {
  const track = {
    readyState: 'live',
    getSettings: () => ({ displaySurface: 'monitor' }),
    addEventListener() {},
    stop: onStop,
  };
  return {
    active: true,
    getVideoTracks: () => [track],
    getTracks: () => [track],
  };
}

test('a timed out portal request blocks overlapping permission prompts', async () => {
  let resolveFirst;
  let requests = 0;
  let stopped = 0;
  const { window, timers } = makeHarness(() => {
    requests += 1;
    return new Promise((resolve) => { if (requests === 1) resolveFirst = resolve; });
  });

  const first = window.prepareComputerUseCapture();
  timers[0]();
  assert.equal(await first, false);
  assert.equal(await window.prepareComputerUseCapture(), false);
  assert.equal(requests, 1);

  resolveFirst(makeStream(() => { stopped += 1; }));
  await new Promise(setImmediate);
  assert.equal(stopped, 1);
  window.prepareComputerUseCapture();
  assert.equal(requests, 2);
});

test('non-Wayland desktops never request a screen-share stream', async () => {
  let requests = 0;
  const { window } = makeHarness(
    () => { requests += 1; return Promise.resolve(makeStream(() => {})); },
    undefined,
    { needsStream: false },
  );

  assert.equal(await window.prepareComputerUseCapture(), false);
  assert.equal(requests, 0);
});

test('ownership rejection stops the acquired screen stream', async () => {
  let stopped = 0;
  const { window } = makeHarness(
    () => Promise.resolve(makeStream(() => { stopped += 1; })),
    async () => { throw new Error('owner IPC unavailable'); }
  );

  assert.equal(await window.prepareComputerUseCapture(), false);
  assert.equal(stopped, 1);
});

function taskReconcileHarness(fetch, timers = globalThis) {
  const reconcileStart = source.indexOf('function scheduleAgentTaskReconciliation()');
  const reconcileEnd = source.indexOf('window.computerUseNeedsCaptureStream = function ()', reconcileStart);
  assert.ok(reconcileStart >= 0 && reconcileEnd > reconcileStart);

  let _agentTaskReconcileTimer = null;
  let _agentTaskReconcileInFlight = false;
  const _agentTaskMissingCounts = new Map();
  const document = { hidden: false };
  const window = {
    _agentTaskMap: new Map([['task-1', { id: 'task-1', status: 'running' }]]),
    AgentHUD: { updateAgentTaskHUD() {} },
  };
  let tick;
  const setInterval = (callback) => { tick = callback; return 1; };
  const clearInterval = () => {};
  const { setTimeout, clearTimeout } = timers;
  eval(source.slice(reconcileStart, reconcileEnd));
  scheduleAgentTaskReconciliation();
  return { window, tick };
}

test('successful task polling retires a task missing from the server twice', async () => {
  const { window, tick } = taskReconcileHarness(async () => ({ ok: true, json: async () => ({ tasks: [] }) }));
  await tick();
  assert.equal(window._agentTaskMap.has('task-1'), true);
  await tick();
  assert.equal(window._agentTaskMap.has('task-1'), false);
});

test('a stalled task response body is aborted and later polls can reconcile', async () => {
  const pending = new Map();
  let timerId = 0;
  const timers = {
    setTimeout(callback, delay) {
      const id = ++timerId;
      pending.set(id, { callback, delay });
      return id;
    },
    clearTimeout(id) { pending.delete(id); },
  };
  let bodyStarted;
  const reading = new Promise(resolve => { bodyStarted = resolve; });
  let signal;
  let requests = 0;
  const { window, tick } = taskReconcileHarness(async (_url, options) => {
    if (++requests !== 1) return { ok: true, json: async () => ({ tasks: [] }) };
    signal = options.signal;
    return { ok: true, json() {
      bodyStarted();
      return new Promise(() => {});
    } };
  }, timers);
  const stalled = tick();
  await reading;
  assert.equal(pending.size, 1);
  const deadline = pending.values().next().value;
  assert.equal(deadline.delay, 4000);
  deadline.callback();
  await stalled;
  assert.equal(pending.size, 0);
  assert.equal(signal.aborted, true);
  assert.equal(window._agentTaskMap.has('task-1'), true);

  await tick();
  await tick();
  assert.equal(requests, 3);
  assert.equal(window._agentTaskMap.has('task-1'), false);
});

test('a failed display lookup yields no reusable frame instead of throwing', async () => {
  const liveStart = source.indexOf('async function captureComputerUseLiveStream(provider)');
  const liveEnd = source.indexOf('var computerUseBrokerProvider', liveStart);
  assert.ok(liveStart >= 0 && liveEnd > liveStart);

  const stream = makeStream(() => {});
  const _computerUseStream = stream;
  const S = {};
  const window = { captureFrameFromStream: async () => ({ dataUrl: 'data:image/png;base64,AA==' }) };
  const boundCaptureBridgeRegionImage = async (dataUrl) => dataUrl;
  eval(source.slice(liveStart, liveEnd));

  const provider = { getComputerUseDisplayCount: async () => { throw new Error('IPC gone'); } };
  assert.equal(await captureComputerUseLiveStream(provider), null);
});

test('a failed frame read yields no reusable frame for the fallback', async () => {
  const liveStart = source.indexOf('async function captureComputerUseLiveStream(provider)');
  const liveEnd = source.indexOf('var computerUseBrokerProvider', liveStart);
  assert.ok(liveStart >= 0 && liveEnd > liveStart);

  const stream = makeStream(() => {});
  const _computerUseStream = stream;
  const S = {};
  const boundCaptureBridgeRegionImage = async (dataUrl) => dataUrl;
  const provider = { getComputerUseDisplayCount: async () => 1 };

  for (const captureFrameFromStream of [
    async () => null,
    async () => { throw new Error('frame unavailable'); },
  ]) {
    const window = { captureFrameFromStream };
    eval(source.slice(liveStart, liveEnd));
    assert.equal(await captureComputerUseLiveStream(provider), null);
  }
});
