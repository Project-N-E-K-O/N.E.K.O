'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

// static/app/app-terminal-control.js: the controller's pre-handover check
// (unsaved child windows are asked about one by one, and a window that is busy
// with a memory import is never closed) and the model check on promotion.
// static/app/app-websocket.js: what a read-only page does at the end of a
// turn, and the language it sends when it gains control.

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
  const timeouts = new Set();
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
    // Tracked so stop() can clear them: a pending 10 s reset timer would
    // otherwise keep the test process alive.
    setTimeout: (fn, ms, ...args) => {
      const id = setTimeout(() => {
        timeouts.delete(id);
        fn(...args);
      }, ms);
      timeouts.add(id);
      return id;
    },
    clearTimeout: (id) => {
      timeouts.delete(id);
      clearTimeout(id);
    },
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
  (extra.preload || []).forEach(([source, filename]) => vm.runInContext(source, context, { filename }));
  vm.runInContext(SOURCE, context, { filename: 'app-terminal-control.js' });
  const stop = () => {
    intervals.forEach((id) => clearInterval(id));
    timeouts.forEach((id) => clearTimeout(id));
  };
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

function pageConfig(modelPath, extra) {
  return { json: async () => ({ success: modelPath !== null, model_type: 'live2d', model_path: modelPath, ...extra }) };
}

function loadModelHost(responses, reloadModel) {
  const fetches = [];
  const reloads = [];
  const env = loadModule({}, {
    window: {
      lanlan_config: { lanlan_name: 'Lan' },
      handleModelReload: async (name, options) => {
        reloads.push(name);
        // Like the real helper: true once the model is applied.
        return reloadModel ? reloadModel(options || {}) : true;
      },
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

test('a lighting change alone is reloaded on promotion', async () => {
  // Same VRM file, new lighting saved by the controller: page_config says so.
  const { control, fetches, reloads, stop } = loadModelHost([
    pageConfig('same.vrm', { lighting: { ambient: 0.4 } }), pageConfig('same.vrm', { lighting: { ambient: 0.9 } }),
  ]);
  try {
    setRole(control, 'readonly');
    await new Promise((resolve) => setTimeout(resolve, 20));
    setRole(control, 'controller');
    await until(() => reloads.length === 1);
    assert.equal(fetches.length, 2);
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

test('a model reload that failed is retried on the next promotion', async () => {
  // Like handleModelReload: a failure is only thrown when asked for with
  // throwOnError; otherwise it is reported on the page and returns normally.
  let failNext = true;
  const { control, fetches, reloads, stop } = loadModelHost(
    [pageConfig('m1'), pageConfig('m2'), pageConfig('m2'), pageConfig('m2')],
    async (options) => {
      if (!failNext) return;
      failNext = false;
      if (options.throwOnError) throw new Error('model load failed');
    },
  );
  try {
    setRole(control, 'readonly');
    setRole(control, 'controller');
    await until(() => reloads.length === 1);
    await new Promise((resolve) => setTimeout(resolve, 20));

    // The backend model stays m2, but the page still shows m1.
    setRole(control, 'readonly');
    await new Promise((resolve) => setTimeout(resolve, 20));
    setRole(control, 'controller');
    await until(() => reloads.length === 2);
    assert.deepEqual(reloads, ['Lan', 'Lan']);
    assert.ok(fetches.length >= 2);
  } finally {
    stop();
  }
});

test('a model reload that fails after the page was locked again is retried on the next promotion', async () => {
  // The lock-time snapshot is taken while the promotion's reload still runs:
  // it holds the backend's new model although that reload then fails.
  const failing = deferred();
  let firstCall = true;
  const { control, reloads, stop } = loadModelHost(
    [pageConfig('m1'), pageConfig('m2'), pageConfig('m2'), pageConfig('m2')],
    async () => {
      if (!firstCall) return true;
      firstCall = false;
      await failing.promise;
      throw new Error('model load failed');
    },
  );
  try {
    setRole(control, 'readonly');
    setRole(control, 'controller');
    await until(() => reloads.length === 1);
    setRole(control, 'readonly'); // snapshot: m2, never shown
    await new Promise((resolve) => setTimeout(resolve, 20));
    failing.resolve();
    await new Promise((resolve) => setTimeout(resolve, 20));

    setRole(control, 'controller');
    await until(() => reloads.length === 2);
  } finally {
    stop();
  }
});

test('a model reload that ends up not applied is retried on the next promotion', async () => {
  // handleModelReload resolves false instead of throwing when it joined
  // another caller's reload that failed, or when a newer reload replaced it.
  let firstCall = true;
  const { control, reloads, stop } = loadModelHost(
    [pageConfig('m1'), pageConfig('m2'), pageConfig('m2'), pageConfig('m2')],
    async () => {
      if (!firstCall) return true;
      firstCall = false;
      return false;
    },
  );
  try {
    setRole(control, 'readonly');
    setRole(control, 'controller');
    await until(() => reloads.length === 1);
    await new Promise((resolve) => setTimeout(resolve, 20));

    setRole(control, 'readonly');
    await new Promise((resolve) => setTimeout(resolve, 20));
    setRole(control, 'controller');
    await until(() => reloads.length === 2);
  } finally {
    stop();
  }
});

// ---- Demotion stops this page's own input --------------------------------------

test('losing control cancels a microphone that is still starting', () => {
  // The permission prompt or the device is still opening, so S.isRecording is
  // not set yet: only the start's cancellation stops it from capturing later.
  const invalidated = [];
  const stopped = [];
  const { control, stop } = loadModule({}, {
    window: {
      invalidatePendingMicStart: () => invalidated.push(true),
      stopRecording: () => stopped.push(true),
    },
  });
  try {
    setRole(control, 'readonly');
    assert.equal(invalidated.length, 1);
    assert.deepEqual(stopped, []);  // nothing was recording yet
  } finally {
    stop();
  }
});

// ---- app-websocket.js: read-only turn end, promotion handshake -------------

const WS_SOURCE = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-websocket.js'), 'utf8');

// The source from startMarker up to endMarker (included when keepEnd).
function wsFunction(startMarker, endMarker, name, globals, keepEnd = false) {
  const start = WS_SOURCE.indexOf(startMarker);
  const found = WS_SOURCE.indexOf(endMarker, start);
  const end = keepEnd ? found + endMarker.length : found;
  assert.ok(start > 0 && found > start, `${name} found`);
  const ctx = vm.createContext(globals);
  return vm.runInContext(`(function(){ ${WS_SOURCE.slice(start, end)}\n return ${name}; })()`, ctx);
}

function readonlyTurnEnd(turn) {
  const calls = { structured: 0, subtitles: [], emotions: [], music: [] };
  const win = {
    nekoTerminalControl: { isReadonly: () => true },
    finalizeSubtitleAsStructured: () => { calls.structured += 1; },
    translateAndShowSubtitle: async (text) => { calls.subtitles.push(text); },
    analyzeEmotion: async (text) => { calls.emotions.push(text); },
    processMusicCommands: (text) => { calls.music.push(text); },
    _geminiTurnFullText: 'full text',
    ...turn,
  };
  win.AssistantTurnPipeline = {
    getSnapshot: () => ({
      fullText: win._geminiTurnFullText || '',
      isStructured: !!win._turnIsStructured,
      spokenSplit: !!win._geminiTurnSpokenSplit,
      spokenText: typeof win.getGeminiTurnSpokenText === 'function'
        ? win.getGeminiTurnSpokenText()
        : (win._geminiTurnSpokenText || ''),
    }),
    getActiveBubble: () => win.currentGeminiMessage || null,
    getTurnBubbles: () => win.currentTurnGeminiBubbles || [],
    clearSpokenState: () => {
      win._geminiTurnSpokenText = '';
      win._geminiTurnSpokenSplit = false;
    },
    clearActiveBubble: () => { win.currentGeminiMessage = null; },
    setTurnBubbles: (b) => { win.currentTurnGeminiBubbles = Array.isArray(b) ? b : []; },
  };
  const finalizeAssistantTurn = wsFunction(
    '    function finalizeAssistantTurn(assistantTurnId, options) {',
    '    function ensureAssistantTurnStarted(',
    'finalizeAssistantTurn',
    { window: win, S: { messageReactionTarget: null }, Node: { ELEMENT_NODE: 1 }, console,
      setTimeout: (fn) => { fn(); return 1; }, emitAssistantLifecycleEvent: () => {} },
  );
  finalizeAssistantTurn('turn-1');
  return calls;
}

test('a read-only page keeps the spoken subtitle of a structured turn', () => {
  const calls = readonlyTurnEnd({
    _turnIsStructured: true,
    _geminiTurnSpokenSplit: true,
    getGeminiTurnSpokenText: () => 'the spoken summary',
  });
  assert.equal(calls.structured, 0);
  // Its subtitle is finished as on the controller; no emotion or music request.
  assert.deepEqual([calls.subtitles, calls.emotions, calls.music], [['the spoken summary'], [], []]);
});

test('a read-only page finishes the subtitle of a plain reply without asking for an emotion', () => {
  // The last sentence may have no punctuation: only the turn end shows it.
  const calls = readonlyTurnEnd({});
  assert.deepEqual([calls.subtitles, calls.emotions, calls.structured], [['full text'], [], 0]);
});

test('a read-only page may still ask for subtitle translations, and nothing else is written', async () => {
  // Translation only computes; every other same-origin write stays blocked.
  const LOCK_SOURCE = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-readonly-lock.js'), 'utf8');
  const fetched = [];
  const context = {
    window: {
      location: { href: 'http://127.0.0.1:48911/', origin: 'http://127.0.0.1:48911' },
      addEventListener() {},
      fetch: async (url, init) => { fetched.push([init.method, url]); return { ok: true }; },
    },
    document: { documentElement: { classList: { add() {}, remove() {} } }, head: { appendChild() {} },
      createElement: () => ({}) },
    navigator: {},
    URL,
    console: { info() {}, log() {}, warn() {} },
  };
  context.window.window = context.window;
  vm.createContext(context);
  vm.runInContext(LOCK_SOURCE, context, { filename: 'app-readonly-lock.js' });
  context.window.nekoReadonlyLock.lock();
  await context.window.fetch('/api/translate', { method: 'POST' });
  await assert.rejects(context.window.fetch('/api/memory/save', { method: 'POST' }));
  await assert.rejects(context.window.fetch('/api/translate/other', { method: 'POST' }));
  assert.deepEqual(fetched, [['POST', '/api/translate']]);
});

test('a read-only page closes a structured turn without spoken text as its placeholder', () => {
  assert.equal(readonlyTurnEnd({ _turnIsStructured: true }).structured, 1);
  assert.equal(readonlyTurnEnd({
    _turnIsStructured: true,
    _geminiTurnSpokenSplit: true,
    getGeminiTurnSpokenText: () => '  ',
  }).structured, 1);
});

function promotionHandshake(pendingClear) {
  const sent = [];
  const calls = [];
  const S = {
    socket: { readyState: 1 },
    _conversationLanguageClearPending: pendingClear,
    // onopen marked a greeting check while read-only; the model was not ready.
    _greetingCheckPending: true,
    _greetingCheckIsSwitch: true,
    _greetingCheckReason: 'ws-open',
  };
  const win = {};
  wsFunction(
    '    window.nekoResendConnectHandshake = function nekoResendConnectHandshake() {',
    '\n    };\n',
    'window.nekoResendConnectHandshake',
    {
      window: win,
      S,
      WebSocket: { OPEN: 1 },
      getWebSocketLanlanName: () => 'Lan',
      getConversationLanguageForCurrentCharacter: () => 'en',
      _syncRenderLanguageToBackend: (lng) => sent.push({ render_language: lng }),
      _syncClearedLanguageToBackend: (lng, name) => {
        S._conversationLanguageClearPending = null;
        sent.push({ clear_language_preference: true, render_language: lng, name });
      },
      _sendVisitBind: async () => { calls.push('visit_bind'); },
      _syncVmcStateOnConnect: () => calls.push('vmc'),
      syncGameWindowStateOnWsConnect: () => calls.push('game'),
      announceCaptureBridgeStatus: () => true,
      reannounceCaptureBridgeWhenReady: () => {},
      _resetGreetingCheckRetry: (clearTimer) => calls.push(`greeting retry reset ${clearTimer}`),
    },
    true,
  );
  win.nekoResendConnectHandshake();
  return { sent, calls, S };
}

test('gaining control sends the page language the backend should render in', () => {
  const { sent, calls } = promotionHandshake(null);
  assert.deepEqual(sent, [{ render_language: 'en' }]);
  assert.ok(calls.includes('game'));
});

test('gaining control drops a greeting check marked while read-only', () => {
  // Sent later (once the model is ready) it would greet in the middle of the
  // conversation this page joins.
  const { S, calls } = promotionHandshake(null);
  assert.equal(S._greetingCheckPending, false);
  assert.equal(S._greetingCheckIsSwitch, false);
  assert.equal(S._greetingCheckReason, '');
  assert.ok(calls.includes('greeting retry reset true'));
});

test('gaining control still sends a language clear this page has pending', () => {
  assert.deepEqual(promotionHandshake({ characterName: 'Lan' }).sent,
    [{ clear_language_preference: true, render_language: 'en', name: 'Lan' }]);
  // A clear for another character is dropped; the page language still goes.
  const other = promotionHandshake({ characterName: 'Other' });
  assert.deepEqual(other.sent, [{ render_language: 'en' }]);
  assert.equal(other.S._conversationLanguageClearPending, null);
});

test('a desktop chat window asks once for its role when its socket opens', () => {
  // It borrows the pet window's socket and may open after that socket's role
  // frame. Pet windows, browser pages and unlocked pages ask nothing.
  const cases = [
    ['/chat', true, 1],
    ['/chat_full', true, 1],
    ['/', true, 0],
    ['/chat', false, 0],
  ];
  for (const [pathname, multiWindow, expected] of cases) {
    const listeners = {};
    const { sent, stop } = loadModule([], {
      window: {
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        __NEKO_MULTI_WINDOW__: multiWindow,
        location: { pathname, href: 'http://127.0.0.1' + pathname },
      },
    });
    (listeners['voice-input-socket-open'] || []).forEach((fn) => fn({}));
    const syncs = sent.filter((message) => message.op === 'sync');
    assert.deepEqual(
      syncs,
      expected ? [{ action: 'terminal_control', op: 'sync', initial: true }] : [],
      `${pathname} multiWindow=${multiWindow}`,
    );
    stop();
  }
});

function cardDocument() {
  const byId = new Map();
  const makeElement = () => {
    const attrs = new Map();
    const children = new Map();
    const clicks = [];
    const el = {
      hidden: false,
      textContent: '',
      style: {},
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 380, height: 100 }),
      setAttribute: (key, value) => attrs.set(key, String(value)),
      getAttribute: (key) => (attrs.has(key) ? attrs.get(key) : null),
      addEventListener: (type, fn) => { if (type === 'click') clicks.push(fn); },
      click: () => clicks.forEach((fn) => fn({})),
      appendChild() {},
      querySelector(selector) {
        if (!children.has(selector)) children.set(selector, makeElement());
        return children.get(selector);
      },
      set innerHTML(_value) {},
    };
    return el;
  };
  const body = {
    appendChild(el) { if (el.id) byId.set(el.id, el); },
  };
  return {
    byId,
    doc: {
      body,
      head: { appendChild() {} },
      documentElement: {},
      getElementById: (id) => byId.get(id) || null,
      querySelectorAll: () => [],
      createElement: makeElement,
    },
  };
}

test('the locked card is an island of the desktop chat window and not shown in its pet window', () => {
  // The desktop pet window only takes clicks where its shell lists them; the
  // chat window reports its own islands, so the card is shown there instead.
  const cases = [
    ['/', false, true],
    ['/chat', true, true],
    ['/', true, false],
  ];
  for (const [pathname, multiWindow, shown] of cases) {
    const { byId, doc } = cardDocument();
    const refreshes = [];
    const { control, stop } = loadModule([], {
      window: {
        __NEKO_MULTI_WINDOW__: multiWindow,
        location: { pathname, href: 'http://127.0.0.1' + pathname },
        dispatchEvent: (event) => refreshes.push(event.type),
      },
      globals: {
        document: doc,
        CustomEvent: class { constructor(type) { this.type = type; } },
      },
    });
    control.receive({ event: 'role', role: 'readonly' });
    control.showLockedPrompt();
    const card = byId.get('neko-terminal-queue-card');
    const label = `${pathname} multiWindow=${multiWindow}`;
    if (!shown) {
      assert.equal(card, undefined, label);
      stop();
      continue;
    }
    assert.equal(card.hidden, false, label);
    assert.equal(card.className, 'neko-terminal-queue-card', label);
    assert.equal(card.getAttribute('data-compact-geometry-owner'), 'surface', label);
    assert.equal(card.getAttribute('data-compact-geometry-item'), 'terminalControlCard', label);
    assert.ok(refreshes.includes('neko:compact-interaction-geometry-refresh'), label);
    stop();
  }
});

// A read-only page with the page lock in front of the control module, as
// loaded on the home page. `multiWindow` true: the desktop pet window.
function lockedPage(multiWindow) {
  const LOCK_SOURCE = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-readonly-lock.js'), 'utf8');
  const { byId, doc } = cardDocument();
  doc.documentElement = { classList: { add() {}, remove() {} } };
  const listeners = [];
  const toasts = [];
  const clock = { now: 1000000 };
  const env = loadModule([], {
    preload: [[LOCK_SOURCE, 'app-readonly-lock.js']],
    window: {
      __NEKO_MULTI_WINDOW__: multiWindow,
      addEventListener: (type, fn) => listeners.push([type, fn]),
      dispatchEvent() {},
      showStatusToast: (text) => toasts.push(text),
    },
    globals: {
      document: doc,
      navigator: {},
      Date: { now: () => clock.now },
      CustomEvent: class { constructor(type) { this.type = type; } },
    },
  });
  env.control.receive({ event: 'role', role: 'readonly' });
  toasts.length = 0; // the toast for losing control itself
  // An action on the model (or any other locked element), through the lock.
  const act = (type, extra = {}) => {
    const event = {
      type, cancelable: true, target: { nodeType: 1, closest: () => null },
      preventDefault() {}, stopImmediatePropagation() {}, ...extra,
    };
    listeners.filter(([t]) => t === type).forEach(([, fn]) => fn(event));
  };
  const requests = () => env.sent.filter((m) => m.op === 'request' || m.op === 'take_now');
  return { ...env, byId, toasts, clock, act, requests };
}

const CLICK_AGAIN = '焦点在其他终端，再点一次获取焦点';

test('in the desktop pet window a click on something locked says so, and a second one asks for control', () => {
  // The pet window shows no card (its shell only takes clicks on the model,
  // its buttons and elements it lists): the second click is the button.
  const { act, toasts, requests, byId, stop } = lockedPage(true);
  act('click');
  assert.deepEqual(toasts, [CLICK_AGAIN]);
  assert.equal(requests().length, 0, 'one stray click must not take control');
  act('click');
  assert.deepEqual(requests().map((m) => m.op), ['request']);
  assert.equal(byId.get('neko-terminal-queue-card'), undefined);
  act('click'); // waiting for the answer: not asked again
  assert.equal(requests().length, 1);
  stop();
});

test('a browser page still answers a click on something locked with the card', () => {
  const { act, toasts, requests, byId, stop } = lockedPage(false);
  act('click');
  assert.equal(byId.get('neko-terminal-queue-card').hidden, false);
  act('click');
  assert.deepEqual(toasts, []);
  assert.equal(requests().length, 0);
  stop();
});

test('in the desktop pet window a second click after the hint is gone starts over', () => {
  const { act, toasts, requests, clock, stop } = lockedPage(true);
  act('click');
  clock.now += 3000;
  act('click');
  assert.deepEqual(toasts, [CLICK_AGAIN, CLICK_AGAIN]);
  assert.equal(requests().length, 0);
  clock.now += 2999;
  act('click');
  assert.equal(requests().length, 1);
  stop();
});

test('in the desktop pet window a tap counts once and a key is not a click', () => {
  const { act, toasts, requests, stop } = lockedPage(true);
  act('touchstart');
  act('click'); // the tap's own click
  assert.deepEqual(toasts, [CLICK_AGAIN]);
  assert.equal(requests().length, 0);
  act('keydown', { key: 'a' });
  assert.equal(requests().length, 0);
  assert.equal(toasts[1], '可通过语音按钮或聊天栏获取焦点');
  act('touchstart');
  act('click');
  assert.equal(requests().length, 1);
  stop();
});

test('in the desktop pet window taps that bring no click still ask on the second one', () => {
  // The lock cancels touchstart, so by the Touch Events spec the browser
  // sends no click for the tap: the tap itself has to count.
  const { act, toasts, requests, clock, stop } = lockedPage(true);
  act('touchstart');
  assert.deepEqual(toasts, [CLICK_AGAIN]);
  clock.now += 400;
  act('touchstart');
  assert.deepEqual(requests().map((m) => m.op), ['request']);
  stop();

  // A mouse click a while after a tap is a press of its own.
  const page = lockedPage(true);
  page.act('touchstart');
  page.clock.now += 1000;
  page.act('click');
  assert.equal(page.requests().length, 1);
  page.stop();
});

test('in the desktop pet window the fingers of one pinch are one tap', () => {
  const { act, toasts, requests, clock, stop } = lockedPage(true);
  act('touchstart', { touches: [{}] });
  act('touchstart', { touches: [{}, {}] }); // the second finger
  assert.deepEqual(toasts, [CLICK_AGAIN]);
  assert.equal(requests().length, 0, 'a pinch on the model must not take control');
  clock.now += 400;
  act('touchstart', { touches: [{}] });
  assert.deepEqual(requests().map((m) => m.op), ['request']);
  stop();
});

test('a shown card that changes its content asks the desktop chat window to recount', () => {
  // queued -> confirming: longer text, no take-now button; the clickable
  // area the chat window reported for the card must follow.
  const { byId, doc } = cardDocument();
  const refreshes = [];
  const { control, stop } = loadModule([], {
    window: {
      __NEKO_MULTI_WINDOW__: true,
      location: { pathname: '/chat', href: 'http://127.0.0.1/chat' },
      dispatchEvent: (event) => refreshes.push(event.type),
    },
    globals: {
      document: doc,
      CustomEvent: class { constructor(type) { this.type = type; } },
    },
  });
  control.receive({ event: 'role', role: 'readonly' });
  control.receive({ event: 'queue', state: 'queued' });
  const card = byId.get('neko-terminal-queue-card');
  assert.equal(card.hidden, false);
  const before = refreshes.length;
  control.receive({ event: 'queue', state: 'confirming' });
  assert.equal(card.getAttribute('data-mode'), 'queue');
  assert.equal(card.hidden, false);
  assert.ok(refreshes.length > before, 'no geometry refresh after the content changed');
  stop();
});

function fakeTimers() {
  let next = 1;
  const pending = new Map();
  return {
    setTimeout: (fn, ms) => { const id = next++; pending.set(id, { fn, ms }); return id; },
    clearTimeout: (id) => { pending.delete(id); },
    // Runs the timers due now (not the ones they schedule).
    runDue() {
      const due = [...pending.entries()];
      pending.clear();
      due.forEach(([, timer]) => timer.fn());
      return due.map(([, timer]) => timer.ms);
    },
    count: () => pending.size,
  };
}

function petWindow(extraWindow = {}) {
  const { byId, doc } = cardDocument();
  const toasts = [];
  const timers = fakeTimers();
  const env = loadModule([], {
    window: {
      __NEKO_MULTI_WINDOW__: true,
      dispatchEvent() {},
      showStatusToast: (text) => toasts.push(text),
      ...extraWindow,
    },
    globals: {
      document: doc,
      setTimeout: timers.setTimeout,
      clearTimeout: timers.clearTimeout,
      CustomEvent: class { constructor(type) { this.type = type; } },
    },
  });
  return { ...env, byId, toasts, timers };
}

test('a queued request in the desktop pet window is told where it stands in a toast', () => {
  // No card in the pet window: queued / confirming are said in a toast, also
  // when a blocked action is tried while queued (not the generic lock hint).
  const { control, stop, byId, toasts } = petWindow();
  control.receive({ event: 'role', role: 'readonly' });
  toasts.length = 0;
  control.receive({ event: 'queue', state: 'queued' });
  assert.deepEqual(toasts, ['排队中，对方说完这一轮就交给你']);
  // Clicks while that toast is up add none (the lock's own hint stays out too).
  assert.notEqual(control.showLockedPrompt('click'), false);
  assert.notEqual(control.showLockedPrompt('click'), false);
  assert.equal(toasts.length, 1);
  // News from the backend is always said.
  control.receive({ event: 'queue', state: 'confirming' });
  assert.equal(toasts[1], '等待对方确认（对方有未保存的修改，需要对方处理后才能交接）');
  assert.equal(byId.get('neko-terminal-queue-card'), undefined);
  stop();
});

test('a desktop pet window is no longer queued once the request is cancelled in its chat window', () => {
  // Cancelled on the chat window's card: the backend says so on the shared
  // connection, and a click in the pet window asks again.
  const { control, stop, sent } = petWindow();
  const requests = () => sent.filter((m) => m.op === 'request');
  control.receive({ event: 'role', role: 'readonly' });
  control.receive({ event: 'queue', state: 'queued' });
  control.requestControl();
  assert.equal(requests().length, 0, 'still queued: only told so');
  control.receive({ event: 'queue', state: 'cancelled' });
  control.requestControl();
  assert.equal(requests().length, 1);
  // An acknowledgement arriving after asking again keeps the new request.
  control.receive({ event: 'queue', state: 'cancelled' });
  control.requestControl();
  assert.equal(requests().length, 1);
  stop();
});

test('a recording desktop pet window keeps saying a handover is coming until it ends', () => {
  const { control, stop, byId, toasts, timers } = petWindow({
    appState: { socket: { readyState: 1, send() {} }, isRecording: true },
  });
  control.receive({ event: 'handover_pending' });
  timers.runDue(); // the 1.5 s delay
  assert.deepEqual(toasts, ['即将交给其他终端']);
  timers.runDue(); // repeated while it lasts
  timers.runDue();
  assert.deepEqual(toasts, ['即将交给其他终端', '即将交给其他终端', '即将交给其他终端']);
  control.receive({ event: 'handover_cleared' });
  timers.runDue();
  assert.equal(toasts.length, 3);
  assert.equal(byId.get('neko-terminal-queue-card'), undefined);
  stop();
});

test('a repeated handover notice does not announce the handover again', () => {
  // A chat window opened later gets one; its pet window, on the same
  // connection, gets it too.
  const { control, stop, toasts, timers } = petWindow();
  control.receive({ event: 'handover_pending' });
  timers.runDue();
  assert.deepEqual(toasts, ['有其他终端在等待，这一轮说完后将交出焦点']);
  control.receive({ event: 'handover_pending' });
  assert.equal(timers.count(), 0);
  assert.equal(toasts.length, 1);
  stop();
});

test('the goodbye come-back action says a handover is coming instead of timing out', () => {
  // Programmatic returnSession starts a text session, which the backend drops
  // until the handover is done (gated via canExecuteSessionAction). The return
  // ball only clears the goodbye state, which the backend still accepts: it is
  // not held.
  const listeners = [];
  const toasts = [];
  const { control, stop } = loadModule([], {
    window: {
      addEventListener: (type, fn) => listeners.push([type, fn]),
      showStatusToast: (text) => toasts.push(text),
    },
  });
  const element = (match) => ({
    nodeType: 1,
    closest: (selector) => (selector.split(',').map((s) => s.trim()).includes(match) ? {} : null),
  });
  const ball = element('.neko-idle-return-btn');
  const click = (target) => {
    const event = {
      type: 'click', cancelable: true, target, prevented: false,
      preventDefault() { this.prevented = true; }, stopImmediatePropagation() {},
    };
    listeners.filter(([type]) => type === 'click').forEach(([, fn]) => fn(event));
    return event.prevented;
  };
  assert.equal(control.canExecuteSessionAction('returnSession'), true);
  control.receive({ event: 'handover_pending' });
  assert.equal(control.canExecuteSessionAction('returnSession'), false);
  assert.equal(toasts[toasts.length - 1], '即将交给其他终端');
  assert.equal(click(ball), false);
  control.receive({ event: 'handover_cleared' });
  assert.equal(control.canExecuteSessionAction('returnSession'), true);
  stop();
});

test('a read-only page can still close a startup notice that covers it', () => {
  // The changelog / notice / survey overlays cover the whole page; in the
  // desktop pet window there is no card to take control first, so a click
  // inside them passes the lock (their writes to the server stay blocked).
  const LOCK_SOURCE = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-readonly-lock.js'), 'utf8');
  const { doc } = cardDocument();
  doc.documentElement = { classList: { add() {}, remove() {} } };
  const listeners = [];
  const toasts = [];
  const { control, stop } = loadModule([], {
    preload: [[LOCK_SOURCE, 'app-readonly-lock.js']],
    window: {
      __NEKO_MULTI_WINDOW__: true,
      addEventListener: (type, fn) => listeners.push([type, fn]),
      dispatchEvent() {},
      showStatusToast: (text) => toasts.push(text),
    },
    globals: { document: doc, navigator: {}, CustomEvent: class { constructor(type) { this.type = type; } } },
  });
  control.receive({ event: 'role', role: 'readonly' });
  toasts.length = 0;
  const inside = (id) => ({
    nodeType: 1,
    closest: (selector) => (selector.split(',').map((s) => s.trim()).includes(id) ? {} : null),
  });
  const click = (target) => {
    const event = {
      type: 'click', cancelable: true, target, prevented: false,
      preventDefault() { this.prevented = true; }, stopImmediatePropagation() {},
    };
    listeners.filter(([type]) => type === 'click').forEach(([, fn]) => fn(event));
    return event.prevented;
  };
  assert.equal(click(inside('#prominent-notice-overlay')), false);
  // The survey can be skipped, not filled in: its submit would be blocked
  // and the answers lost.
  assert.equal(click(inside('#survey-modal-overlay button[type="button"]')), false);
  assert.deepEqual(toasts, []);
  assert.equal(click(inside('#survey-modal-overlay')), true);
  assert.equal(click({ nodeType: 1, closest: () => null }), true); // the model stays locked
  assert.equal(toasts.length, 1);
  stop();
});

// ---- Screen capture on losing control --------------------------------------

function captureStream() {
  const track = { stops: 0, readyState: 'live', addEventListener() {}, stop() { this.stops += 1; } };
  return { track, active: true, getTracks: () => [track], getVideoTracks: () => [track] };
}

test('losing control releases a screen stream kept for proactive vision', () => {
  // Its stop buttons are locked on a read-only page, and the idle check
  // renews it while proactive vision is on: the capture would never end.
  const stream = captureStream();
  const appState = {
    socket: { readyState: 1, send() {} },
    screenCaptureStream: stream,
    screenCaptureStreamLastUsed: 1,
    screenCaptureStreamIdleTimer: setTimeout(() => {}, 60000),
  };
  const { control, stop } = loadModule({}, { window: { appState } });
  try {
    setRole(control, 'readonly');
    assert.equal(stream.track.stops, 1);
    assert.equal(appState.screenCaptureStream, null);
    assert.equal(appState.screenCaptureStreamIdleTimer, null);
  } finally {
    stop();
  }
});

// app-screen.js, loaded for real: the screen picker is still open when this
// page loses control.
function screenModule(readonly, { electron = false } = {}) {
  const noop = () => {};
  const element = () => ({
    disabled: false, style: {}, dataset: {},
    classList: { add: noop, remove: noop, contains: () => false, toggle: noop },
    addEventListener: noop, removeEventListener: noop, setAttribute: noop, getAttribute: () => null,
    appendChild: noop, querySelector: () => null, querySelectorAll: () => [],
  });
  const picks = [];
  const S = { screenCaptureStream: null, selectedScreenSourceId: null };
  const media = electron
    ? { getUserMedia: () => new Promise((resolve) => picks.push(resolve)) }
    : { getDisplayMedia: () => new Promise((resolve) => picks.push(resolve)) };
  const desktop = electron
    ? { getDesktopCaptureProvider: () => ({}), desktopSourceEnumerationMayPrompt: () => true }
    : {};
  const window = {
    console: { log: noop, info: noop, debug: noop, warn: noop, error: noop },
    location: { pathname: '/', origin: 'http://x', search: '' },
    appState: S, appConst: {}, appUtils: { isMobile: () => false },
    safeT: (k, f) => f, t: (k) => k,
    document: {
      body: element(), documentElement: element(), addEventListener: noop, hasFocus: () => true,
      getElementById: () => element(), querySelector: () => null, querySelectorAll: () => [],
      createElement: () => element(),
    },
    navigator: { userAgent: 'node', mediaDevices: media },
    ...desktop,
    WebSocket: { OPEN: 1 },
    localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
    sessionStorage: { getItem: () => null, setItem: noop, removeItem: noop },
    addEventListener: noop, removeEventListener: noop, dispatchEvent: noop, CustomEvent: function () {},
    setTimeout: () => 0, clearTimeout: noop, setInterval: () => 0, clearInterval: noop,
    nekoTerminalControl: { isReadonly: () => readonly.value },
  };
  window.window = window;
  vm.createContext(window);
  vm.runInContext(fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-screen.js'), 'utf8'), window);
  // Electron: a source picked earlier, opened with getUserMedia (no
  // enumeration). Set after loading: the module resets it on load.
  if (electron) S.selectedScreenSourceId = 'screen:1';
  return { window, S, picks };
}

for (const [lost, electron] of [[true, false], [false, false], [true, true], [false, true]]) {
  const via = electron ? 'opened by the desktop app' : 'picked';
  test(`a screen ${via} after the page ${lost ? 'lost' : 'kept'} control is ${lost ? 'dropped' : 'kept'}`, async () => {
    const readonly = { value: false };
    const { window, S, picks } = screenModule(readonly, { electron });
    const acquiring = window.acquireOrReuseCachedStream({ allowPrompt: true });
    await until(() => picks.length === 1);
    readonly.value = lost;
    const stream = captureStream();
    picks[0](stream);
    const result = await acquiring;
    assert.equal(result, lost ? null : stream);
    assert.equal(S.screenCaptureStream, lost ? null : stream);
    assert.equal(stream.track.stops, lost ? 1 : 0);
  });
}

// ---- Queue state on the requesting page --------------------------------------

function queuedPage() {
  const { byId, doc } = cardDocument();
  const listeners = {};
  const toasts = [];
  const env = loadModule([], {
    window: {
      addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
      showStatusToast: (text) => toasts.push(text),
    },
    globals: { document: doc },
  });
  env.control.receive({ event: 'role', role: 'readonly' });
  env.control.requestControl();
  env.control.receive({ event: 'queue', state: 'queued' });
  const card = byId.get('neko-terminal-queue-card');
  assert.equal(card.hidden, false);
  const requests = () => env.sent.filter((message) => message.op === 'request').length;
  assert.equal(requests(), 1);
  const fire = (type) => (listeners[type] || []).forEach((fn) => fn({}));
  return { ...env, card, requests, fire, toasts };
}

test('a new tid from the backend is used from the next connection on', () => {
  // A duplicated tab gets a new tid. While its socket is open a stale
  // reconnect must build the same URL (app-websocket.js then keeps the open
  // socket instead of opening a second one); the next real connection and the
  // next page load use the new tid.
  const stored = new Map();
  const state = { socket: { readyState: 1, send() {} } };
  const { control, stop } = loadModule([], {
    window: {
      appState: state,
      sessionStorage: { getItem: (key) => stored.get(key) || null, setItem: (key, value) => stored.set(key, value) },
    },
  });
  const first = control.urlQuery();
  assert.ok(!first.includes('tid-new'));
  control.receive({ event: 'role', role: 'readonly', tid: 'tid-new' });
  assert.equal(control.urlQuery(), first);
  assert.equal(stored.get('neko_terminal_tid'), 'tid-new');
  state.socket.readyState = 3; // closed: the reconnect is a new connection
  assert.ok(control.urlQuery().startsWith('tid=tid-new&'));
  stop();
});

test('a refusal already on its way to a withdrawn request says nothing', () => {
  const { control, stop, card, toasts } = queuedPage();
  card.querySelector('.neko-tq-cancel').click();
  toasts.length = 0;
  control.receive({ event: 'denied', reason: 'busy' });
  assert.deepEqual(toasts, []);
  control.requestControl(); // a new request is answered as before
  control.receive({ event: 'denied', reason: 'busy' });
  assert.deepEqual(toasts, ['对方终端正在进行任务，暂时不能切换']);
  stop();
});

test('a queue state the server sent before a cancel does not bring the card back', () => {
  const { control, sent, stop, card, requests } = queuedPage();
  card.querySelector('.neko-tq-cancel').click();
  assert.equal(sent[sent.length - 1].op, 'cancel');
  assert.equal(card.hidden, true);
  control.receive({ event: 'queue', state: 'confirming' }); // already on its way
  assert.equal(card.hidden, true);
  control.requestControl(); // asks again instead of showing the dropped request
  assert.equal(requests(), 2);
  control.receive({ event: 'queue', state: 'queued' });
  assert.equal(card.hidden, false);
  stop();
});

test('after its cancel is acknowledged, the chat window shows a request asked in the pet window', () => {
  // The desktop card lives in the chat window: cancelled there, then asked
  // again from the pet window on the shared connection.
  const { control, stop, card } = queuedPage();
  card.querySelector('.neko-tq-cancel').click();
  control.receive({ event: 'queue', state: 'confirming' }); // sent before the cancel
  assert.equal(card.hidden, true);
  control.receive({ event: 'queue', state: 'cancelled' });
  control.receive({ event: 'queue', state: 'queued' }); // the pet window's request
  assert.equal(card.hidden, false);
  stop();
});

test('the role of a connection is confirmed once, asking only when nobody said it', async () => {
  // The visit bridge waits for this before handing the transport its token.
  const listeners = {};
  const socket = { readyState: 0, send: (text) => sent.push(JSON.parse(text)) };
  const appState = { socket };
  const { control, stop, sent } = loadModule([], {
    window: {
      addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
      appState,
    },
  });
  try {
    const syncs = () => sent.filter((message) => message.op === 'sync').length;
    // Not connected yet: asked as soon as the connection opens.
    const first = control.confirmRole(2000);
    assert.equal(syncs(), 0);
    socket.readyState = 1;
    (listeners['voice-input-socket-open'] || []).forEach((fn) => fn({}));
    assert.equal(syncs(), 1);
    control.receive({ event: 'role', role: 'controller' });  // the answer
    assert.equal(await first, true);
    assert.equal(control.isReadonly(), false);
    // Known on this connection: no more asking.
    assert.equal(await control.confirmRole(2000), true);
    assert.equal(syncs(), 1);
    // A new connection is unknown again.
    appState.socket = { readyState: 1, send: (text) => sent.push(JSON.parse(text)) };
    const again = control.confirmRole(2000);
    assert.equal(syncs(), 2);
    control.receive({ event: 'role', role: 'controller' });
    assert.equal(await again, true);
  } finally {
    stop();
  }
});

test('a role confirmation gives up after its time limit', async () => {
  const { control, stop } = loadModule([], { window: { appState: { socket: null } } });
  try {
    assert.equal(await control.confirmRole(20), false);
  } finally {
    stop();
  }
});

test('a role confirmation without a time limit still waits for the answer', async () => {
  const { control, stop } = loadModule([]);
  try {
    let settled = null;
    control.confirmRole().then((known) => { settled = known; });
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.equal(settled, null);
    control.receive({ event: 'role', role: 'controller' });
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(settled, true);
  } finally {
    stop();
  }
});

test('a read-only page is confirmed by the role frame of its admission', async () => {
  const { control, stop, sent } = loadModule([]);
  try {
    const confirmed = control.confirmRole(2000);
    control.receive({ event: 'role', role: 'readonly' });
    assert.equal(await confirmed, true);
    assert.equal(control.isReadonly(), true);
    // One sync was asked meanwhile (open connection); its answer changes nothing.
    assert.equal(sent.filter((message) => message.op === 'sync').length, 1);
  } finally {
    stop();
  }
});

test('a refusal that ends a withdrawn request lets the next request show its card', () => {
  // Cancelled after the backend had already refused: no cancel acknowledgement
  // comes, the refusal is the last word on that request.
  const { control, stop, card, toasts } = queuedPage();
  card.querySelector('.neko-tq-cancel').click();
  toasts.length = 0;
  control.receive({ event: 'denied', reason: 'busy' });
  assert.deepEqual(toasts, []);
  control.receive({ event: 'queue', state: 'queued' }); // asked again in the pet window
  assert.equal(card.hidden, false);
  stop();
});

test('a handover of the old connection does not hold the new one', () => {
  // Switching character replaces the socket before the old one's close is
  // handled: its handover must not keep blocking the new character.
  const listeners = {};
  const { control, stop } = loadModule([], {
    window: { addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); } },
  });
  control.receive({ event: 'handover_pending' });
  assert.equal(control.blocksProactive(), true);
  (listeners['voice-input-socket-open'] || []).forEach((fn) => fn({}));
  assert.equal(control.blocksProactive(), false);
  // Said again on the new connection when it still applies.
  control.receive({ event: 'handover_pending' });
  assert.equal(control.blocksProactive(), true);
  stop();
});

test('a new read-only connection forgets the queue place of the old one', () => {
  // A character switch replaces the socket before the old one's close is
  // handled, so the disconnect cleanup never runs for it.
  const { control, stop, card, requests, fire } = queuedPage();
  fire('voice-input-socket-open');
  assert.equal(card.hidden, true);
  control.requestControl();
  assert.equal(requests(), 2);
  stop();
});

// ---- Layers open when the page loses control --------------------------------

// app-crop.js, loaded for real on a DOM where every element accepts anything.
function cropModule(readonly = false) {
  const fakeNode = () => {
    const store = {};
    const proxy = new Proxy(function () {}, {
      get(_target, prop) {
        if (prop === Symbol.toPrimitive) return () => 0;
        if (prop === 'then') return undefined;
        if (!(prop in store)) store[prop] = fakeNode();
        return store[prop];
      },
      set(_target, prop, value) { store[prop] = value; return true; },
      apply: () => fakeNode(),
    });
    return proxy;
  };
  const doc = fakeNode();
  doc.createElement = () => fakeNode();
  const window = {
    addEventListener() {},
    removeEventListener() {},
    requestAnimationFrame: () => 0,
    innerWidth: 1000,
    innerHeight: 800,
    nekoTerminalControl: { isReadonly: () => readonly },
  };
  const context = { window, document: doc, navigator: {}, Promise, setTimeout, clearTimeout, console };
  vm.createContext(context);
  const source = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-crop.js'), 'utf8');
  vm.runInContext(source, context, { filename: 'app-crop.js' });
  return window.appCrop;
}

test('the crop overlay can be ended from outside, as a cancel', async () => {
  const crop = cropModule();
  crop.cancel(); // nothing open: nothing happens
  const result = crop.cropImage('data:image/png;base64,AAAA', {});
  crop.cancel();
  assert.equal(await result, null);
});

test('a screenshot that is ready only after the page lost control is not opened for cropping', async () => {
  // The screenshot is still being taken (or the other windows hidden) when
  // control goes: there is no crop overlay yet to cancel at that moment.
  const crop = cropModule(true);
  const opened = new Promise((resolve) => setTimeout(() => resolve('overlay opened'), 200));
  assert.equal(await Promise.race([crop.cropImage('data:image/png;base64,AAAA', {}), opened]), null);
  crop.cancel();
});

test('losing control cancels a screenshot being cropped', () => {
  // The crop overlay covers the page above the card, and the lock blocks its
  // buttons and Esc: left open, the page could only be reloaded.
  const cancels = [];
  const { control, stop } = loadModule({}, {
    window: { appCrop: { cancel: () => cancels.push(true) } },
  });
  try {
    setRole(control, 'readonly');
    assert.equal(cancels.length, 1);
  } finally {
    stop();
  }
});

function lockedDialogPage() {
  const LOCK_SOURCE = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-readonly-lock.js'), 'utf8');
  const { doc } = cardDocument();
  doc.documentElement = { classList: { add() {}, remove() {} } };
  const overlay = () => {
    const attrs = new Set();
    return {
      attrs,
      hasAttribute: (name) => attrs.has(name),
      setAttribute: (name) => attrs.add(name),
      removeAttribute: (name) => attrs.delete(name),
    };
  };
  const nativeDialog = { closes: 0, close() { this.closes += 1; } };
  const open = { overlays: [overlay()], dialogs: [nativeDialog] };
  doc.querySelectorAll = (selector) => (selector === '.modal-overlay' ? open.overlays
    : selector === 'dialog[open]' ? open.dialogs : []);
  const listeners = [];
  const { control, stop } = loadModule([], {
    preload: [[LOCK_SOURCE, 'app-readonly-lock.js']],
    window: { addEventListener: (type, fn) => listeners.push([type, fn]), dispatchEvent() {}, showStatusToast() {} },
    globals: { document: doc, navigator: {}, CustomEvent: class { constructor(type) { this.type = type; } } },
  });
  // An event target inside `el` (null: elsewhere on the page); the real
  // closest() matches the allow attribute only on an element that has it.
  const inside = (el, match) => ({
    nodeType: 1,
    closest: (selector) => {
      const parts = selector.split(',').map((s) => s.trim());
      if (match && parts.includes(match)) return {};
      return el && [...el.attrs].some((a) => parts.includes('[' + a + ']')) ? el : null;
    },
  });
  const blocked = (type, t) => {
    const event = {
      type, key: 'Escape', cancelable: true, target: t, prevented: false,
      preventDefault() { this.prevented = true; }, stopImmediatePropagation() {},
    };
    listeners.filter(([name]) => name === type).forEach(([, fn]) => fn(event));
    return event.prevented;
  };
  return { control, stop, open, overlay, nativeDialog, inside, blocked };
}

test('a read-only page can still answer a dialog that was open when it locked', () => {
  // Confirm / alert / prompt dialogs cover the page above the card; answering
  // is local, and what it would write to the server stays blocked.
  const page = lockedDialogPage();
  const before = page.open.overlays[0];
  page.control.receive({ event: 'role', role: 'readonly' });
  assert.equal(page.blocked('click', page.inside(before, '.modal-overlay')), false);
  assert.equal(page.blocked('keydown', page.inside(before, '.modal-overlay')), false);
  assert.equal(page.blocked('click', page.inside(null, '#crop-overlay')), true); // cancelled instead
  assert.equal(page.blocked('keydown', page.inside(null, '.chat-input')), true);
  page.stop();
});

test('a dialog opened after the page locked stays locked', () => {
  // Timers and other code can still open a dialog on a read-only page; its
  // confirm could change settings the controller shares.
  const page = lockedDialogPage();
  page.control.receive({ event: 'role', role: 'readonly' });
  const later = page.overlay();
  page.open.overlays.push(later);
  assert.equal(page.blocked('click', page.inside(later, '.modal-overlay')), true);
  assert.equal(page.blocked('keydown', page.inside(later, '.modal-overlay')), true);
  // Control back: the marks added on locking are removed again.
  page.control.receive({ event: 'role', role: 'controller' });
  assert.equal(page.open.overlays[0].attrs.size, 0);
  page.stop();
});

test('locking closes a native dialog, which nothing on a locked page could close', () => {
  // showModal() puts it above the card and makes the rest of the page inert.
  const page = lockedDialogPage();
  page.control.receive({ event: 'role', role: 'readonly' });
  assert.equal(page.nativeDialog.closes, 1);
  page.stop();
});

test('the card is above every layer, so control can always be taken back', () => {
  const { doc } = cardDocument();
  const styles = [];
  doc.head = { appendChild: (el) => styles.push(el.textContent) };
  const { control, stop } = loadModule([], { globals: { document: doc } });
  control.receive({ event: 'role', role: 'readonly' });
  control.showLockedPrompt();
  assert.match(styles.join('\n'), /z-index: 2147483647;/);
  stop();
});

test('in the desktop compact chat bar the card sits on the bar, wherever the window is', () => {
  // The shell sizes the chat window differently by state, so the window's top
  // centre moves around; the bar is where the user looks.
  const run = (pathname, multiWindow, mode) => {
    const { byId, doc } = cardDocument();
    const listeners = {};
    let bar = { left: 600, top: 500, width: 300, height: 200 };
    const { control, stop } = loadModule([], {
      window: {
        __NEKO_MULTI_WINDOW__: multiWindow,
        location: { pathname, href: 'http://127.0.0.1' + pathname },
        innerWidth: 1000,
        innerHeight: 800,
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        dispatchEvent() {},
        // The host's public API, as left once the chat host has loaded (its
        // internal parts object is deleted by then).
        reactChatWindowHost: {
          isDesktopHomeCompactSurfaceRoute: () => true,
          getChatSurfaceMode: () => mode,
          getCompactSurfaceBaseRect: () => bar,
        },
      },
      globals: { document: doc, CustomEvent: class { constructor(type) { this.type = type; } } },
    });
    control.receive({ event: 'role', role: 'readonly' });
    control.showLockedPrompt();
    const card = byId.get('neko-terminal-queue-card');
    const moveBar = (next) => {
      bar = next;
      (listeners['neko:desktop-compact-layout-change'] || []).forEach((fn) => fn({}));
    };
    return { card, moveBar, stop };
  };

  const desktop = run('/chat', true, 'compact');
  // centred on the bar, 12px above it (card 380x100)
  assert.deepEqual([desktop.card.style.left, desktop.card.style.top, desktop.card.style.transform],
    ['560px', '388px', 'none']);
  // bar dragged to the top right: no room above, so below it, kept on screen
  desktop.moveBar({ left: 900, top: 40, width: 300, height: 200 });
  assert.deepEqual([desktop.card.style.left, desktop.card.style.top], ['612px', '252px']);
  desktop.stop();

  for (const [pathname, multiWindow, mode] of [['/', false, 'compact'], ['/chat', true, 'full']]) {
    const page = run(pathname, multiWindow, mode);
    assert.equal(page.card.style.left, '', `${pathname} ${mode}`); // the stylesheet places it
    assert.equal(page.card.style.transform, '', `${pathname} ${mode}`);
    page.stop();
  }
});

test('asking for control without a connection says so instead of doing nothing', () => {
  // Server down or reconnecting: the request cannot be sent, and the page
  // stays read-only until the connection is back.
  const toasts = [];
  const appState = { socket: { readyState: 3, send() { throw new Error('closed'); } } };
  const { control, stop } = loadModule({}, {
    window: { appState, showStatusToast: (text) => toasts.push(text) },
  });
  try {
    setRole(control, 'readonly');
    toasts.length = 0;
    control.requestControl();
    assert.deepEqual(toasts, ['WebSocket未连接！']);
    assert.equal(control.isReadonly(), true);
    // Connected again: the request goes out, no toast.
    const sent = [];
    appState.socket = { readyState: 1, send: (text) => sent.push(JSON.parse(text)) };
    toasts.length = 0;
    control.requestControl();
    assert.deepEqual(toasts, []);
    assert.equal(sent[sent.length - 1].op, 'request');
  } finally {
    stop();
  }
});

// ---- Child windows that refuse to close --------------------------------------

function plainWindow({ refuses = false, onClose = null } = {}) {
  const win = {
    closed: false,
    focused: 0,
    focus() { win.focused += 1; },
    // A page whose beforeunload refuses stays open (the desktop app keeps it
    // open without asking).
    close() {
      if (onClose) onClose();
      if (!refuses) win.closed = true;
    },
  };
  return win;
}

test('a child window that refuses to close keeps control here, whatever page it is', async () => {
  // The module knows two editor pages; any other page that guards itself the
  // standard way (beforeunload) must not be taken for closed either.
  const editor = plainWindow({ refuses: true });
  const plain = plainWindow();
  const toasts = [];
  const { control, sent, stop } = loadModule({ editor, plain }, {
    window: { showStatusToast: (text) => toasts.push(text) },
  });
  try {
    control.receive({ type: 'terminal_control', event: 'check', check_id: 9, phase: 'final' });
    await until(() => sent.filter((m) => m.op === 'check_reply').length === 2);
    // "confirming" first: the backend waits for the answer instead of a timeout.
    assert.deepEqual(sent.filter((m) => m.op === 'check_reply').map((m) => [m.check_id, m.answer]),
      [[9, 'confirming'], [9, 'declined']]);
    assert.equal(plain.closed, true);
    assert.equal(editor.closed, false);
    assert.equal(editor.focused, 1);
    assert.deepEqual(toasts, ['有窗口还有未保存的修改或正在进行的任务，处理后才能切换']);
  } finally {
    stop();
  }
});

test('child windows that close hand control over as before', async () => {
  const { control, sent, stop } = loadModule({ a: plainWindow(), b: plainWindow() });
  try {
    control.receive({ type: 'terminal_control', event: 'check', check_id: 10, phase: 'final' });
    await until(() => sent.filter((m) => m.op === 'check_reply').length === 2);
    // "confirming" goes out before closing (any window may ask); "ok" follows
    // at once when they all close.
    assert.deepEqual(sent.filter((m) => m.op === 'check_reply').map((m) => m.answer), ['confirming', 'ok']);
  } finally {
    stop();
  }
});

test('no child windows: the final check answers ok without confirming', async () => {
  const { control, sent, stop } = loadModule({});
  try {
    control.receive({ type: 'terminal_control', event: 'check', check_id: 12, phase: 'final' });
    await until(() => sent.some((m) => m.op === 'check_reply'));
    assert.deepEqual(sent.filter((m) => m.op === 'check_reply').map((m) => m.answer), ['ok']);
  } finally {
    stop();
  }
});

test('a browser leave dialog that blocks this page for long still ends in a handover when left', async () => {
  // A browser asks inside close() itself and blocks this page until the user
  // answers, so "confirming" must already be out when close() is called.
  // Leaving closes the window, so control is handed over however long that took.
  let answersAtClose = null;
  const editor = plainWindow({
    refuses: true,
    onClose: () => { answersAtClose = sent.filter((m) => m.op === 'check_reply').map((m) => m.answer); },
  });
  let release;
  const answered = new Promise((resolve) => { release = resolve; });
  let paused = false;
  const pausingSetTimeout = (fn, ms) => {
    if (ms === 100 && !paused) {
      paused = true;
      answered.then(() => setTimeout(fn, 0));
      return 0;
    }
    return setTimeout(fn, ms);
  };
  const { control, sent, stop } = loadModule({ editor }, { globals: { setTimeout: pausingSetTimeout } });
  try {
    control.receive({ type: 'terminal_control', event: 'check', check_id: 11, phase: 'final' });
    await until(() => sent.some((m) => m.op === 'check_reply'));
    await new Promise((resolve) => setTimeout(resolve, 300)); // the dialog is still up
    assert.deepEqual(answersAtClose, ['confirming']);
    assert.deepEqual(sent.filter((m) => m.op === 'check_reply').map((m) => m.answer), ['confirming']);
    editor.closed = true; // "Leave"
    release();
    await until(() => sent.filter((m) => m.op === 'check_reply').length === 2);
    assert.equal(sent.filter((m) => m.op === 'check_reply')[1].answer, 'ok');
  } finally {
    stop();
  }
});

// ---- Capture while read-only -------------------------------------------------

function lockModule() {
  const LOCK_SOURCE = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app-readonly-lock.js'), 'utf8');
  const proto = {
    getUserMedia: async () => 'mic-stream',
    getDisplayMedia: async () => 'screen-stream',
  };
  const mediaDevices = Object.create(proto);
  // Common dialogs: each one adds a .modal-overlay to the page.
  const overlays = [];
  const overlay = () => {
    const attrs = new Set();
    const el = {
      hasAttribute: (name) => attrs.has(name),
      setAttribute: (name) => attrs.add(name),
      removeAttribute: (name) => attrs.delete(name),
      allowed: () => attrs.has('data-neko-readonly-allow'),
    };
    overlays.push(el);
    return el;
  };
  // Native <dialog>: showModal / close on the prototype, as in the browser.
  class HTMLDialogElement {
    constructor() { this.open = false; this.isConnected = true; }
    showModal() { this.open = true; }
    close() { this.open = false; }
  }
  const dialogProto = { showModal: HTMLDialogElement.prototype.showModal, close: HTMLDialogElement.prototype.close };
  const window = {
    addEventListener() {}, XMLHttpRequest: function () {}, fetch: async () => 'ok', location: { href: 'http://127.0.0.1/' },
    HTMLDialogElement,
    showAlert: () => { overlay(); return Promise.resolve(true); },
    showConfirm: () => { overlay(); return Promise.resolve(true); },
    showDecisionPrompt: (config) => { overlay(); return Promise.resolve(config.answer); },
  };
  window.XMLHttpRequest.prototype = { open() {}, send() {} };
  const context = {
    window,
    navigator: { mediaDevices },
    document: {
      documentElement: { classList: { add() {}, remove() {} } },
      head: { appendChild() {} },
      createElement: () => ({}),
      querySelectorAll: (selector) => (selector === '.modal-overlay' ? overlays.slice() : []),
    },
    URL, Promise, console, setTimeout, DOMException,
  };
  vm.createContext(context);
  vm.runInContext(LOCK_SOURCE, context, { filename: 'app-readonly-lock.js' });
  return { lock: window.nekoReadonlyLock, mediaDevices, proto, window, overlays, overlay, HTMLDialogElement, dialogProto };
}

test('a read-only page starts no capture, from any feature, and gets the calls back after', async () => {
  const { lock, mediaDevices, proto } = lockModule();
  // Not locked (a single terminal): the browser's own functions, untouched.
  assert.equal(Object.prototype.hasOwnProperty.call(mediaDevices, 'getUserMedia'), false);
  assert.equal(await mediaDevices.getUserMedia({ audio: true }), 'mic-stream');

  lock.lock();
  for (const call of ['getUserMedia', 'getDisplayMedia']) {
    await assert.rejects(mediaDevices[call]({ video: true }), (error) => error.name === 'NotAllowedError', call);
  }

  lock.unlock();
  assert.equal(Object.prototype.hasOwnProperty.call(mediaDevices, 'getUserMedia'), false);
  assert.equal(mediaDevices.getDisplayMedia, proto.getDisplayMedia);
  assert.equal(await mediaDevices.getDisplayMedia({ video: true }), 'screen-stream');
});

test('an alert opened while read-only can be closed; a confirm opened then stays locked', async () => {
  const { lock, window, overlays } = lockModule();
  const showAlert = window.showAlert;
  lock.lock();
  await window.showAlert('notice');     // e.g. the content filter notice from a copied message
  await window.showConfirm('change a setting?');
  assert.equal(overlays[0].allowed(), true);
  assert.equal(overlays[1].allowed(), false);

  lock.unlock();
  assert.equal(window.showAlert, showAlert);
  assert.equal(overlays[0].allowed(), false);
  await window.showAlert('as before');  // the controller: untouched
  assert.equal(overlays[2].allowed(), false);
});

test('a native modal dialog asked for while read-only opens once the page has control again', () => {
  const { lock, HTMLDialogElement, dialogProto } = lockModule();
  const conflict = new HTMLDialogElement();
  const dropped = new HTMLDialogElement();
  lock.lock();
  conflict.showModal(); // a profile-sync result that arrived after the page locked
  dropped.showModal();
  dropped.close();      // given up by its code meanwhile: never opens
  assert.equal(conflict.open, false);

  lock.unlock();
  assert.equal(conflict.open, true);
  assert.equal(dropped.open, false);
  assert.equal(HTMLDialogElement.prototype.showModal, dialogProto.showModal);
  assert.equal(HTMLDialogElement.prototype.close, dialogProto.close);
});

test('a decision prompt that arrives after the page lost control opens once it has control again', async () => {
  // Prepared while the page had control (autostart, screen-sharing
  // suggestion): it keeps Tab inside itself and cannot be closed, so shown
  // now, a keyboard could not reach the card.
  const { lock, window, overlays } = lockModule();
  const showDecisionPrompt = window.showDecisionPrompt;
  lock.lock();
  const answer = window.showDecisionPrompt({ answer: 'later' });
  await Promise.resolve();
  assert.equal(overlays.length, 0);

  lock.unlock();
  assert.equal(window.showDecisionPrompt, showDecisionPrompt);
  assert.equal(overlays.length, 1);
  assert.equal(await answer, 'later');
  assert.equal(await window.showDecisionPrompt({ answer: 'accept' }), 'accept'); // the controller: untouched
});

// ---- The card in the browser's top layer -------------------------------------

function popoverCardDocument() {
  const { byId, doc } = cardDocument();
  const calls = [];
  const makeElement = doc.createElement;
  doc.createElement = () => {
    const el = makeElement();
    let open = false;
    el.showPopover = () => { calls.push('show'); open = true; };
    el.hidePopover = () => { calls.push('hide'); open = false; };
    el.matches = (selector) => selector === ':popover-open' && open;
    return el;
  };
  return { byId, doc, calls };
}

test('the card is shown in the top layer, and goes back on top when shown again', () => {
  // No full-page layer added later can cover it, so control can always be
  // taken back; one shown above it meanwhile is passed again.
  const { byId, doc, calls } = popoverCardDocument();
  const { control, stop } = loadModule([], {
    window: { dispatchEvent() {} },
    globals: { document: doc, CustomEvent: class { constructor(type) { this.type = type; } } },
  });
  control.receive({ event: 'role', role: 'readonly' });
  control.showLockedPrompt();
  const card = byId.get('neko-terminal-queue-card');
  assert.equal(card.getAttribute('popover'), 'manual');
  assert.deepEqual(calls, ['show']);
  control.showLockedPrompt(); // shown again
  assert.deepEqual(calls, ['show', 'hide', 'show']);
  card.querySelector('.neko-tq-hide').click();
  assert.equal(card.hidden, true);
  assert.deepEqual(calls, ['show', 'hide', 'show', 'hide']);
  stop();
});

// ---- Proactive chat leader across a handover (static/app/app-proactive.js) ----

function proactivePages() {
  const PROACTIVE_SOURCE = flatDomainScript('static/app/app-proactive.js');
  const clock = { now: 1000000 };
  const channels = [];
  const queue = [];
  class FakeBroadcastChannel {
    constructor(name) { this.name = name; this.onmessage = null; channels.push(this); }
    postMessage(data) {
      const copy = JSON.parse(JSON.stringify(data));
      channels.forEach((peer) => {
        if (peer !== this && peer.name === this.name) queue.push(() => peer.onmessage && peer.onmessage({ data: copy }));
      });
    }
    close() {}
  }
  // withControl: the real app-terminal-control.js in the same page, in place
  // of the stand-in below.
  const page = (pathname, readonly, withControl = false) => {
    const timers = new Map();
    let nextTimer = 1;
    const appState = {
      proactiveChatEnabled: true, proactiveNewsChatEnabled: true, proactiveChatInterval: 10,
      proactiveChatBackoffLevel: 0, proactiveChatTimer: null, isRecording: false,
      isProactiveChatRunning: false, _proactiveStartupDelayApplied: true,
    };
    const control = { readonly };
    const window = {
      console: { log() {}, info() {}, debug() {}, warn() {}, error() {} },
      location: { pathname, origin: 'http://127.0.0.1' },
      appState,
      appConst: {},
      lastUserInputTime: 0,
      localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
      document: {
        activeElement: null, hasFocus: () => true, addEventListener() {},
        body: { classList: { contains: () => false }, getAttribute: () => null },
        getElementById: () => null, querySelector: () => null,
      },
      navigator: { userAgent: 'node' },
      addEventListener() {},
      setTimeout(fn, delay) { const id = nextTimer++; timers.set(id, { fn, delay }); return id; },
      clearTimeout(id) { timers.delete(id); },
      setInterval: () => 0, // heartbeats are not needed here
      clearInterval() {},
      fetch: () => Promise.resolve({ ok: true, status: 200, json: async () => ({ success: false, action: 'pass' }) }),
      BroadcastChannel: FakeBroadcastChannel,
      nekoTerminalControl: { blocksProactive: () => control.readonly },
    };
    if (withControl) {
      delete window.nekoTerminalControl;
      appState.socket = { readyState: 1, send() {} };
      Object.assign(window, {
        WebSocket: { OPEN: 1 }, URL, Promise, sessionStorage: { getItem: () => null, setItem() {} },
        dispatchEvent() {}, CustomEvent: class { constructor(type) { this.type = type; } },
      });
      Object.assign(window.document, documentStub(), window.document);
    }
    window.window = window;
    vm.createContext(window);
    window.__clock = clock;
    vm.runInContext('Date.now = () => globalThis.__clock.now;', window);
    vm.runInContext(PROACTIVE_SOURCE, window, { filename: 'app-proactive.js' });
    if (withControl) vm.runInContext(SOURCE, window, { filename: 'app-terminal-control.js' });
    return {
      proactive: window.appProactive,
      terminalControl: window.nekoTerminalControl,
      appState,
      control,
      // What app-terminal-control.js does when this page's role changes.
      setReadonly(value) { control.readonly = value; window.appProactive.onTerminalControlChanged(); },
      scheduled: () => !!(appState.proactiveChatTimer && timers.has(appState.proactiveChatTimer)),
    };
  };
  const flush = () => { while (queue.length) queue.shift()(); };
  return { page, flush };
}

test('control back on a page that lost it: it leads proactive chat once the other page reports read-only', () => {
  // The promoted page hears of its own role before the old controller's
  // rank-99 heartbeat arrives; that heartbeat must make it lead again, with
  // its proactive timer scheduled (it was cleared when the page was demoted).
  const { page, flush } = proactivePages();
  const home = page('/', true);
  const chat = page('/chat', false);
  flush();
  chat.setReadonly(false);
  flush();
  assert.equal(chat.proactive.isProactiveLeader(), true);

  // Control to home: chat is demoted and stops scheduling.
  home.setReadonly(false);
  chat.setReadonly(true);
  flush();
  assert.equal(home.proactive.isProactiveLeader(), true);
  assert.equal(chat.scheduled(), false);

  // Control back to chat: its role frame first, home's heartbeat after.
  chat.setReadonly(false);
  assert.equal(chat.scheduled(), false); // home still looks like the leader
  home.setReadonly(true);
  flush();
  assert.equal(chat.proactive.isProactiveLeader(), true);
  assert.equal(chat.scheduled(), true);
});

test('a controller about to hand over stops proactive chat, and picks it up again if the handover is called off', () => {
  // Through the real terminal-control module: handover_pending makes
  // blocksProactive() true and tells the proactive module at once.
  const { page } = proactivePages();
  const home = page('/', false, true);
  home.terminalControl.receive({ event: 'role', role: 'readonly' });
  home.terminalControl.receive({ event: 'role', role: 'controller' });
  assert.equal(home.proactive.isProactiveLeader(), true);
  assert.equal(home.scheduled(), true);

  home.terminalControl.receive({ event: 'handover_pending' });
  assert.equal(home.terminalControl.blocksProactive(), true);
  assert.equal(home.proactive.isProactiveLeader(), false);
  assert.equal(home.scheduled(), false, 'no proactive chat while handing over');

  home.terminalControl.receive({ event: 'handover_cleared' });
  assert.equal(home.proactive.isProactiveLeader(), true);
  assert.equal(home.scheduled(), true);
});
