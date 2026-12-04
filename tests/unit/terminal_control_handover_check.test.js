'use strict';

// static/app/app-terminal-control.js: the controller's pre-handover check
// (unsaved child windows are asked about one by one, and a window that is busy
// with a memory import is never closed) and the model check on promotion.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const SOURCE = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-terminal-control.js'), 'utf8');
const MEMORY_DIALOG_ID = 'memory-unsaved-switch-dialog';

function memoryWindow() {
  const win = {
    closed: false,
    dialogOpen: false,
    closeCalls: 0,
    _memoryHasUnsavedChanges: true,
    _memoryImportInProgress: false,
    focus() {},
    close() { win.closed = true; },
    closeMemoryBrowser() {
      // Its own close path opens the Save / Discard / Cancel dialog.
      win.closeCalls += 1;
      win.dialogOpen = true;
    },
    document: {
      getElementById(id) {
        return id === MEMORY_DIALOG_ID ? { hidden: !win.dialogOpen } : null;
      },
    },
  };
  return win;
}

function documentStub() {
  return {
    body: null,
    head: { appendChild() {} },
    documentElement: {},
    getElementById: () => null,
    querySelectorAll: () => [],
    createElement: () => ({ setAttribute() {}, appendChild() {}, addEventListener() {}, querySelector: () => null }),
  };
}

function loadModule(childWindows, extra = {}) {
  const sent = [];
  const intervals = new Set();
  const storage = new Map();
  const window = {
    addEventListener() {},
    removeEventListener() {},
    sessionStorage: {
      getItem: (key) => (storage.has(key) ? storage.get(key) : null),
      setItem: (key, value) => storage.set(key, String(value)),
    },
    location: { pathname: '/', href: 'http://127.0.0.1/' },
    appState: {
      socket: { readyState: 1, send: (text) => sent.push(JSON.parse(text)) },
    },
    _openedWindows: childWindows,
    ...(extra.window || {}),
  };
  const context = {
    window,
    WebSocket: { OPEN: 1 },
    setTimeout,
    clearTimeout,
    setInterval: (fn, ms) => {
      const id = setInterval(fn, ms);
      intervals.add(id);
      return id;
    },
    clearInterval: (id) => {
      intervals.delete(id);
      clearInterval(id);
    },
    Promise,
    URL,
    console,
    document: documentStub(),
    ...(extra.globals || {}),
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: 'app-terminal-control.js' });
  const stop = () => intervals.forEach((id) => clearInterval(id));
  return { control: window.nekoTerminalControl, sent, stop };
}

async function until(predicate, timeoutMs = 3000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  throw new Error('condition not reached');
}

test('a window that starts importing while another one asks is not closed', async () => {
  const first = memoryWindow();
  const second = memoryWindow();
  second._memoryHasUnsavedChanges = false;
  const { control, sent, stop } = loadModule({ first, second });
  try {
    await runScenario(control, sent, first, second);
  } finally {
    stop(); // a dialog left open would keep polling
  }
});

async function runScenario(control, sent, first, second) {
  control.receive({ type: 'terminal_control', event: 'check', check_id: 7, phase: 'request' });
  await until(() => first.closeCalls === 1);
  assert.deepEqual(sent.map((m) => m.answer), ['confirming']);

  // While the user answers the first window, the second one starts an import
  // with unsaved edits; then the first window is saved and closes.
  second._memoryImportInProgress = true;
  second._memoryHasUnsavedChanges = true;
  first.closed = true;

  await until(() => sent.length === 2);
  assert.equal(sent[1].check_id, 7);
  assert.equal(sent[1].answer, 'busy');
  assert.equal(second.closeCalls, 0);
  assert.equal(second.closed, false);
}

// ---- Model check on promotion ------------------------------------------------

function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

function pageConfig(modelPath) {
  return { json: async () => ({ success: modelPath !== null, model_type: 'live2d', model_path: modelPath }) };
}

function loadModelHost(responses) {
  const fetches = [];
  const reloads = [];
  const env = loadModule({}, {
    window: {
      lanlan_config: { lanlan_name: 'Lan' },
      handleModelReload: async (name) => { reloads.push(name); },
    },
    globals: {
      fetch: (url) => {
        fetches.push(url);
        const next = responses.shift();
        return next && next.promise ? next.promise : Promise.resolve(next);
      },
    },
  });
  return { ...env, fetches, reloads };
}

function setRole(control, role) {
  control.receive({ type: 'terminal_control', event: 'role', role });
}

test('promotion before the lock-time model snapshot returns still compares and reloads', async () => {
  const snapshot = deferred();
  const { control, fetches, reloads, stop } = loadModelHost([snapshot, pageConfig('new-model')]);
  try {
    setRole(control, 'readonly');
    assert.equal(fetches.length, 1);
    // Control comes back while the snapshot request is still in flight.
    setRole(control, 'controller');
    snapshot.resolve(pageConfig('old-model'));
    await until(() => reloads.length === 1);
    assert.deepEqual(reloads, ['Lan']);
  } finally {
    stop();
  }
});

test('an unchanged model is not reloaded on promotion', async () => {
  const { control, fetches, reloads, stop } = loadModelHost([pageConfig('same'), pageConfig('same')]);
  try {
    setRole(control, 'readonly');
    await new Promise((resolve) => setTimeout(resolve, 20));
    setRole(control, 'controller');
    await until(() => fetches.length === 2);
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.deepEqual(reloads, []);
  } finally {
    stop();
  }
});

test('an unknown lock-time model is resynced once on promotion', async () => {
  const { control, reloads, stop } = loadModelHost([pageConfig(null), pageConfig('current')]);
  try {
    setRole(control, 'readonly');
    setRole(control, 'controller');
    await until(() => reloads.length === 1);
  } finally {
    stop();
  }
});

test('a model check that could not run reloads on the next promotion', async () => {
  // Gaining control the first time, the backend cannot be read: nothing is
  // reloaded. The backend model stays the same afterwards, but the page may
  // still show an older one, so the next promotion reloads once.
  const { control, fetches, reloads, stop } = loadModelHost([
    pageConfig('m1'), pageConfig(null), pageConfig('m2'), pageConfig('m2'),
  ]);
  try {
    setRole(control, 'readonly');
    setRole(control, 'controller');
    await until(() => fetches.length === 2);
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.deepEqual(reloads, []);

    setRole(control, 'readonly');
    setRole(control, 'controller');
    await until(() => reloads.length === 1);
    assert.deepEqual(reloads, ['Lan']);
  } finally {
    stop();
  }
});
