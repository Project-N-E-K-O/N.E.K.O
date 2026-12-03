'use strict';

// The controller's pre-handover check (static/app/app-terminal-control.js):
// unsaved child windows are asked about one by one, and a window that is busy
// (a memory import running) is never closed.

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

function loadModule(childWindows) {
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
