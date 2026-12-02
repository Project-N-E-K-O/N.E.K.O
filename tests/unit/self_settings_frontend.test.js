'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const APP_SETTINGS_PATH = path.join(ROOT, 'static', 'app', 'app-settings.js');
const APP_WEBSOCKET_PATH = path.join(ROOT, 'static', 'app', 'app-websocket.js');
const APP_ASK_PATH = path.join(ROOT, 'static', 'app', 'app-nekopower-ask.js');
const POPUP_CONFIG_PATH = path.join(ROOT, 'static', 'avatar', 'avatar-ui-popup-config.js');

function makeResponse(ok, status, etag, data) {
  return {
    ok,
    status,
    headers: {
      get(name) {
        return String(name).toLowerCase() === 'etag' ? etag : null;
      },
    },
    json: async () => data,
  };
}

function createSettingsEnv(serverQueue) {
  const store = new Map([
    [
      'project_neko_settings',
      JSON.stringify({
        subtitleEnabled: false,
        focusModeEnabled: false,
        mergeMessagesEnabled: false,
        independentAsrEnabled: false,
        independentAsrProviderPreference: 'auto',
        voiceInputResourceOptimizationEnabled: true,
      }),
    ],
    ['neko_noise_reduction', '0'],
  ]);
  const events = [];
  const subtitleCalls = [];
  const getCalls = [];
  const postCalls = [];
  let queueIndex = 0;

  class FakeCustomEvent {
    constructor(type, init) {
      this.type = type;
      this.detail = init ? init.detail : undefined;
    }
  }

  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    CustomEvent: FakeCustomEvent,
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      const timer = setTimeout(fn, ms);
      if (timer && typeof timer.unref === 'function') timer.unref();
      return timer;
    },
    clearTimeout,
    localStorage: {
      getItem(key) { return store.has(key) ? store.get(key) : null; },
      setItem(key, value) { store.set(key, String(value)); },
      removeItem(key) { store.delete(key); },
    },
    document: { getElementById() { return null; } },
    fetch(url, opts) {
      if (opts && opts.method === 'POST') {
        const record = { url, opts, headers: opts.headers || {}, body: JSON.parse(opts.body) };
        postCalls.push(record);
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-99"', {
          success: true,
          revision: 99,
          settings: record.body,
          decisions: {},
        }));
      }
      getCalls.push({ url, opts });
      const next = serverQueue[Math.min(queueIndex, serverQueue.length - 1)];
      queueIndex += 1;
      return Promise.resolve(next);
    },
  };

  sandbox.window = {
    appState: {
      subtitleEnabled: false,
      focusModeEnabled: false,
      mergeMessagesEnabled: false,
      independentAsrEnabled: false,
      independentAsrProviderPreference: 'auto',
      voiceInputResourceOptimizationEnabled: true,
      settingsHydrated: false,
      independentAsrAuthoritative: false,
      voiceInputResourceOptimizationAuthoritative: false,
      independentAsrProviderPreferenceAuthoritative: false,
    },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    subtitleBridge: {
      setSubtitleEnabled(enabled, options) {
        subtitleCalls.push({ enabled, options });
      },
      setUserLanguage() {},
    },
    scheduleProactiveChat() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent(event) {
      events.push(event.type);
      return true;
    },
  };

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
  return {
    S: sandbox.window.appState,
    win: sandbox.window,
    mod: sandbox.window.appSettings,
    events,
    subtitleCalls,
    getCalls,
    postCalls,
  };
}

test('app-settings refreshFromServer deduplicates revisions, updates ETag, preserves pending edits, and runs side effects', async () => {
  const env = createSettingsEnv([
    // Boot GET: revision 1
    makeResponse(true, 200, '"conversation-settings-1"', {
      success: true,
      revision: 1,
      settings: {
        subtitleEnabled: false,
        focusModeEnabled: false,
        mergeMessagesEnabled: false,
        independentAsrEnabled: false,
        independentAsrProviderPreference: 'auto',
        voiceInputResourceOptimizationEnabled: true,
      },
      decisions: {},
    }),
    // Refresh GET: revision 2 (subtitleEnabled flipped to true, focusModeEnabled flipped to true)
    makeResponse(true, 200, '"conversation-settings-2"', {
      success: true,
      revision: 2,
      settings: {
        subtitleEnabled: true,
        focusModeEnabled: true,
        mergeMessagesEnabled: true,
        independentAsrEnabled: false,
        independentAsrProviderPreference: 'faster_whisper',
        voiceInputResourceOptimizationEnabled: false,
      },
      decisions: {},
    }),
  ]);

  // Wait for boot GET to settle.
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(env.getCalls.length, 1);

  // Reset side-effect counters after boot.
  env.events.length = 0;
  env.subtitleCalls.length = 0;
  env.S.independentAsrAuthoritative = false;
  env.S.voiceInputResourceOptimizationAuthoritative = false;
  env.S.independentAsrProviderPreferenceAuthoritative = false;

  // Duplicate/stale notice (revision <= 1) skips fetching.
  const skipped = await env.mod.refreshFromServer({ revision: 1 });
  assert.equal(skipped, false);
  assert.equal(env.getCalls.length, 1);

  // Fresh notice (revision 2) fetches and merges with all runtime side effects.
  const applied = await env.mod.refreshFromServer({ revision: 2 });
  assert.equal(applied, true);
  assert.equal(env.getCalls.length, 2);
  assert.equal(env.S.subtitleEnabled, true);
  assert.equal(env.S.focusModeEnabled, true);
  assert.equal(env.S.independentAsrProviderPreference, 'faster_whisper');
  assert.equal(env.S.voiceInputResourceOptimizationEnabled, false);

  // Side effect 1: subtitleBridge.setSubtitleEnabled called with persist:false.
  assert.deepEqual(JSON.parse(JSON.stringify(env.subtitleCalls)), [
    { enabled: true, options: { persist: false, source: 'server-settings-refresh' } },
  ]);
  // Side effect 2: neko:conversation-settings-hydrated dispatched.
  assert.ok(env.events.includes('neko:conversation-settings-hydrated'));
  // Side effect 3: all three authoritative flags set.
  assert.equal(env.S.independentAsrAuthoritative, true);
  assert.equal(env.S.voiceInputResourceOptimizationAuthoritative, true);
  assert.equal(env.S.independentAsrProviderPreferenceAuthoritative, true);

  // Repeat of revision 2 is deduplicated.
  const skippedRepeat = await env.mod.refreshFromServer({ revision: 2 });
  assert.equal(skippedRepeat, false);
  assert.equal(env.getCalls.length, 2);

  // Subsequent save sends the updated ETag ("conversation-settings-2") instead of stale rev 1.
  env.S.mergeMessagesEnabled = false;
  await env.mod.syncSettingsToServer({ userInitiated: true });
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.postCalls[0].headers['If-Match'], '"conversation-settings-2"');
});

test('app-settings refreshFromServer preserves unsaved pending local edits', async () => {
  const store = new Map([
    [
      'project_neko_settings',
      JSON.stringify({ subtitleEnabled: false, focusModeEnabled: false }),
    ],
    ['neko_noise_reduction', '0'],
  ]);
  let getCount = 0;
  let postFailedOnce = false;
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    CustomEvent: class { constructor(type) { this.type = type; } },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout,
    localStorage: {
      getItem(k) { return store.has(k) ? store.get(k) : null; },
      setItem(k, v) { store.set(k, String(v)); },
      removeItem(k) { store.delete(k); },
    },
    document: { getElementById() { return null; } },
    fetch(_url, opts) {
      if (opts && opts.method === 'POST') {
        postFailedOnce = true;
        // Fail the POST so focusModeEnabled stays in _pendingSettingsKeys.
        return Promise.resolve(makeResponse(false, 500, null, { success: false, error: 'temporary' }));
      }
      getCount += 1;
      if (getCount === 1) {
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, focusModeEnabled: false },
          decisions: {},
        }));
      }
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
        success: true,
        revision: 2,
        settings: { subtitleEnabled: true, focusModeEnabled: false },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { subtitleEnabled: false, focusModeEnabled: false, settingsHydrated: false },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    scheduleProactiveChat() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  // User edits focusModeEnabled locally, POST fails -> stays pending.
  sandbox.window.appState.focusModeEnabled = true;
  await sandbox.window.appSettings.syncSettingsToServer({ userInitiated: true });
  assert.equal(postFailedOnce, true);

  // Server refresh brings revision 2 with subtitleEnabled=true, focusModeEnabled=false.
  const ok = await sandbox.window.appSettings.refreshFromServer({ revision: 2 });
  assert.equal(ok, true);
  // Untouched server field adopted, pending local edit preserved!
  assert.equal(sandbox.window.appState.subtitleEnabled, true);
  assert.equal(sandbox.window.appState.focusModeEnabled, true);
});

test('avatar-ui-popup-config re-syncs checkboxes on hydrated event when settings popup is open without leaking listeners', () => {
  const listeners = new Map();
  let styleUpdates = 0;
  const makeCheckbox = () => ({
    checked: false,
    updateStyle() { styleUpdates += 1; },
  });
  const checkboxes = {
    '#live2d-merge-messages': makeCheckbox(),
    '#live2d-proactive-chat': makeCheckbox(),
    '#live2d-proactive-vision': makeCheckbox(),
  };
  const popup = {
    id: 'live2d-popup-settings',
    isConnected: true,
    style: { display: 'none' },
    querySelector(sel) { return checkboxes[sel] || null; },
  };
  const sandbox = {
    AVATAR_POPUP_ANIMATION_DURATION_MS: 200,
    requestAnimationFrame(fn) { fn(); },
    document: {
      querySelector(sel) { return checkboxes[sel] || null; },
      getElementById(id) { return id === 'live2d-popup-settings' ? popup : null; },
    },
    window: {
      mergeMessagesEnabled: false,
      proactiveChatEnabled: false,
      proactiveVisionEnabled: true,
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type).add(fn);
      },
      removeEventListener(type, fn) {
        if (listeners.has(type)) listeners.get(type).delete(fn);
      },
    },
    console: { log() {}, warn() {} },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(POPUP_CONFIG_PATH, 'utf8'), sandbox);

  const hydratedListeners = listeners.get('neko:conversation-settings-hydrated');
  const countBeforeLive2d = hydratedListeners.size;
  const onPopupShow1 = sandbox.createSettingsPopupShowSync('live2d');
  assert.equal(typeof onPopupShow1, 'function');
  assert.equal(hydratedListeners.size, countBeforeLive2d + 1);
  const onPopupShow2 = sandbox.createSettingsPopupShowSync('live2d');
  // Calling twice for the same prefix must replace the previous listener without leaking duplicates.
  assert.equal(hydratedListeners.size, countBeforeLive2d + 1);

  const fireHydrated = () => {
    for (const fn of hydratedListeners) fn();
  };

  // Popup closed: hydrated event does not touch checkboxes.
  sandbox.window.mergeMessagesEnabled = true;
  sandbox.window.proactiveChatEnabled = true;
  fireHydrated();
  assert.equal(checkboxes['#live2d-merge-messages'].checked, false);
  assert.equal(styleUpdates, 0);

  // Popup visible: hydrated event re-runs checkbox sync.
  popup.style.display = 'flex';
  onPopupShow2.call({}, popup, 'settings');
  assert.equal(checkboxes['#live2d-merge-messages'].checked, true);
  assert.equal(checkboxes['#live2d-proactive-chat'].checked, true);

  sandbox.window.mergeMessagesEnabled = false;
  sandbox.window.proactiveChatEnabled = false;
  sandbox.window.proactiveVisionEnabled = false;
  fireHydrated();
  assert.equal(checkboxes['#live2d-merge-messages'].checked, false);
  assert.equal(checkboxes['#live2d-proactive-chat'].checked, false);
  // proactive-vision is inverted (Privacy Mode ON when proactiveVisionEnabled is false).
  assert.equal(checkboxes['#live2d-proactive-vision'].checked, true);
});

test('app-websocket handles conversation_settings_changed before turn gates and syncs ui_language', () => {
  const source = fs.readFileSync(APP_WEBSOCKET_PATH, 'utf8');
  const avatarIdx = source.indexOf("if (response.type === 'chat_avatar_changed')");
  const settingsIdx = source.indexOf("if (response.type === 'conversation_settings_changed')");
  const gateIdx = source.indexOf('suppressAssistantStreamUntilNextSession', avatarIdx);
  assert.ok(avatarIdx > 0, 'chat_avatar_changed handler must exist');
  assert.ok(settingsIdx > avatarIdx, 'conversation_settings_changed should sit right after chat_avatar_changed');
  assert.ok(gateIdx > settingsIdx, 'conversation_settings_changed must run before turn gates');

  const block = source.slice(settingsIdx, source.indexOf('return;', settingsIdx) + 7);
  assert.match(block, /window\.appSettings\?\.refreshFromServer\?\.\(response\)/);
  assert.match(block, /response\.ui_language/);
  assert.match(block, /window\.changeLanguage/);
});

test('app-nekopower-ask sync preserves non-local task-agent cards when /api/agent/questions is agent_unreadable', async () => {
  const messages = [];
  const nextId = (() => { let n = 0; return () => `msg-${++n}`; })();
  const chatApi = {
    getState() { return { messages }; },
    appendMessage(msg) {
      const record = Object.assign({ id: msg.id || nextId() }, msg);
      messages.push(record);
      return record;
    },
    updateMessage(id, patchObj) {
      const idx = messages.findIndex((m) => m.id === id);
      if (idx >= 0) messages[idx] = Object.assign({}, messages[idx], patchObj);
    },
    removeMessage(id) {
      const idx = messages.findIndex((m) => m.id === id);
      if (idx >= 0) messages.splice(idx, 1);
    },
  };

  let questionsPayload = { questions: [] };
  let answerStatus = 504;
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout(fn, ms) {
      const timer = setTimeout(fn, ms);
      if (timer && typeof timer.unref === 'function') timer.unref();
      return timer;
    },
    clearTimeout,
    document: { createElement() { return { style: {}, dataset: {}, addEventListener() {}, appendChild() {} }; } },
    fetch(url, opts) {
      if (String(url).includes('/api/agent/questions')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => questionsPayload,
        });
      }
      if (opts && opts.method === 'POST') {
        return Promise.resolve({
          ok: false,
          status: answerStatus,
          json: async () => ({ success: false }),
        });
      }
      return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
    },
  };
  sandbox.window = {
    lanlan_config: { lanlan_name: 'Lanlan' },
    reactChatWindowHost: chatApi,
    t(key, _fb) { return key; },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_ASK_PATH, 'utf8'), sandbox);

  const askApi = sandbox.window.NekoPowerAsk;
  assert.ok(askApi, 'NekoPowerAsk must initialize');

  // Open one task-agent card AND one local self-settings card.
  askApi.receive({
    task_id: 'task-agent-1',
    title: 'Code task',
    lanlan_name: 'Lanlan',
    route: 'task_agent',
    question: { id: 'q-agent-1', kind: 'permission', options: ['once', 'deny'], question: 'Run shell?' },
  });
  askApi.receive({
    task_id: 'self-settings:Lanlan:ss-old',
    title: 'Confirm setting change',
    lanlan_name: 'Lanlan',
    route: null,
    question: { id: 'ss-old', kind: 'permission', category: 'self_setting', options: ['once', 'deny'], question: 'Old setting?' },
  });
  assert.equal(messages.length, 2);

  // Partial response: agent_server unreadable -> only a NEW local self-settings card is returned.
  questionsPayload = {
    agent_unreadable: true,
    questions: [
      {
        task_id: 'self-settings:Lanlan:ss-new',
        title: 'Confirm setting change',
        lanlan_name: 'Lanlan',
        route: null,
        question: { id: 'ss-new', kind: 'permission', category: 'self_setting', options: ['once', 'deny'], question: 'New setting?' },
      },
    ],
  };

  await askApi.sync();

  const byTaskId = new Map(messages.map((m) => [m.blocks[0].taskId, m.blocks[0]]));
  // Non-local task-agent card MUST remain pending (not closed by partial local-only response).
  assert.equal(byTaskId.get('task-agent-1').state, 'pending');
  // Stale local self-settings card IS closed because main_server is authoritative for local cards.
  assert.equal(byTaskId.get('self-settings:Lanlan:ss-old').state, 'closed');
  // New local self-settings card IS displayed.
  assert.equal(byTaskId.get('self-settings:Lanlan:ss-new').state, 'pending');

  // On 504 ambiguous answer for a non-local card during agent_unreadable, answer() MUST return unsure=true (not gone=true).
  const resAgent = await askApi.answer('task-agent-1', 'q-agent-1', { choice: 'once' });
  assert.equal(resAgent.unsure, true);
  assert.equal(Boolean(resAgent.gone), false);

  // Whereas for an absent local self-settings card during agent_unreadable, main_server IS authoritative -> gone=true.
  const resLocal = await askApi.answer('self-settings:Lanlan:ss-old', 'ss-old', { choice: 'once' });
  assert.equal(resLocal.gone, true);
  assert.equal(Boolean(resLocal.unsure), false);
});

test('app-settings refreshFromServer uses bounded timeout so hung GET never stalls subsequent POSTs', async () => {
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ subtitleEnabled: false, focusModeEnabled: false })],
    ['neko_noise_reduction', '0'],
  ]);
  let getCount = 0;
  let postCount = 0;
  let abortedCount = 0;
  const scheduledCallbacks = [];

  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    CustomEvent: class { constructor(type) { this.type = type; } },
    AbortController: class {
      constructor() { this.signal = { aborted: false }; }
      abort() { this.signal.aborted = true; abortedCount += 1; }
    },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      if (ms >= 5000) {
        // Trigger request timeout immediately on next tick so test runs fast without sleeping.
        const id = scheduledCallbacks.length + 1;
        scheduledCallbacks.push(fn);
        setImmediate(() => {
          if (scheduledCallbacks[id - 1]) fn();
        });
        return id;
      }
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout(id) {
      if (typeof id === 'number' && id > 0 && id <= scheduledCallbacks.length) {
        scheduledCallbacks[id - 1] = null;
      } else {
        clearTimeout(id);
      }
    },
    localStorage: {
      getItem(k) { return store.has(k) ? store.get(k) : null; },
      setItem(k, v) { store.set(k, String(v)); },
      removeItem(k) { store.delete(k); },
    },
    document: { getElementById() { return null; } },
    fetch(_url, opts) {
      if (opts && opts.method === 'POST') {
        postCount += 1;
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-3"', {
          success: true,
          revision: 3,
          settings: { subtitleEnabled: false, focusModeEnabled: true },
        }));
      }
      getCount += 1;
      if (getCount === 1) {
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, focusModeEnabled: false },
          decisions: {},
        }));
      }
      // Second GET (from refreshFromServer) hangs indefinitely unless bounded by timeout.
      return new Promise(() => {});
    },
  };
  sandbox.window = {
    AbortController: sandbox.AbortController,
    appState: { subtitleEnabled: false, focusModeEnabled: false, settingsHydrated: false },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    scheduleProactiveChat() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  const refreshed = await sandbox.window.appSettings.refreshFromServer({ revision: 2 });
  assert.equal(refreshed, false);
  assert.equal(abortedCount, 1);

  // Subsequent POST chained onto _syncChainTail must still execute promptly!
  sandbox.window.appState.focusModeEnabled = true;
  await sandbox.window.appSettings.syncSettingsToServer({ userInitiated: true });
  assert.equal(postCount, 1);
});

test('app-settings refreshFromServer preserves pre-GET cross-window edits newer than last ETag', async () => {
  const storageListeners = [];
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ subtitleEnabled: false, focusModeEnabled: false })],
    ['neko_noise_reduction', '0'],
  ]);
  let getCount = 0;

  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    CustomEvent: class { constructor(type) { this.type = type; } },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout,
    localStorage: {
      getItem(k) { return store.has(k) ? store.get(k) : null; },
      setItem(k, v) { store.set(k, String(v)); },
      removeItem(k) { store.delete(k); },
    },
    document: { getElementById() { return null; } },
    fetch(_url, opts) {
      if (opts && opts.method === 'POST') {
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-3"', {
          success: true,
          revision: 3,
          settings: { subtitleEnabled: true, focusModeEnabled: true },
        }));
      }
      getCount += 1;
      if (getCount === 1) {
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, focusModeEnabled: false },
          decisions: {},
        }));
      }
      // Server snapshot at rev 2 updated subtitleEnabled=true, while focusModeEnabled is still false on server.
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
        success: true,
        revision: 2,
        settings: { subtitleEnabled: true, focusModeEnabled: false },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { subtitleEnabled: false, focusModeEnabled: false, settingsHydrated: false },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    scheduleProactiveChat() {},
    addEventListener(type, fn) {
      if (type === 'storage') storageListeners.push(fn);
    },
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  // Sibling window edits focusModeEnabled=true via localStorage BEFORE refreshFromServer starts.
  const crossWindowPayload = JSON.stringify({
    subtitleEnabled: false,
    focusModeEnabled: true,
    _sharedWriteMeta: { writerId: 'sibling-window', writeId: 'w-1', explicitSharedKeys: ['focusModeEnabled'] },
  });
  store.set('project_neko_settings', crossWindowPayload);
  for (const fn of storageListeners) {
    fn({ key: 'project_neko_settings', newValue: crossWindowPayload });
  }
  assert.equal(sandbox.window.appState.focusModeEnabled, true);

  // refreshFromServer must adopt subtitleEnabled=true while preserving focusModeEnabled=true from sibling window!
  const ok = await sandbox.window.appSettings.refreshFromServer({ revision: 2 });
  assert.equal(ok, true);
  assert.equal(sandbox.window.appState.subtitleEnabled, true);
  assert.equal(sandbox.window.appState.focusModeEnabled, true);
});

test('app-websocket guards ui_language changes with monotonic revision and all 8 locales fix focusModeEnabled label', () => {
  const wsSource = fs.readFileSync(APP_WEBSOCKET_PATH, 'utf8');
  assert.match(wsSource, /let _lastAppliedUiLanguageRevision = null;/);
  const settingsIdx = wsSource.indexOf("if (response.type === 'conversation_settings_changed')");
  const block = wsSource.slice(settingsIdx, wsSource.indexOf('return;', settingsIdx) + 7);
  assert.match(block, /incomingRevision >= _lastAppliedUiLanguageRevision/);
  assert.match(block, /_lastAppliedUiLanguageRevision = incomingRevision/);

  const expectedLabels = {
    'zh-CN.json': '专注模式',
    'zh-TW.json': '專注模式',
    'en.json': 'Focus mode',
    'ja.json': '集中モード',
    'ko.json': '집중 모드',
    'ru.json': 'Режим фокуса',
    'es.json': 'Modo enfoque',
    'pt.json': 'Modo foco',
  };
  for (const [filename, expected] of Object.entries(expectedLabels)) {
    const loc = JSON.parse(fs.readFileSync(path.join(ROOT, 'static', 'locales', filename), 'utf8'));
    assert.equal(loc.agent.ask.settings.settingKeys.focusModeEnabled, expected, filename);
  }
});


