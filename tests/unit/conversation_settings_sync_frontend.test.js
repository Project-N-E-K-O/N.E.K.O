'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const APP_SETTINGS_PATH = path.join(ROOT, 'static', 'app', 'app-settings.js');
const APP_WEBSOCKET_PATH = path.join(ROOT, 'static', 'app', 'app-websocket.js');
const POPUP_CONFIG_PATH = path.join(ROOT, 'static', 'avatar', 'avatar-ui-popup-config.js');
const I18N_PATH = path.join(ROOT, 'static', 'i18n-i18next.js');
const SUBTITLE_PATH = path.join(ROOT, 'static', 'subtitle', 'subtitle.js');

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
        userLanguage: 'zh',
        focusModeEnabled: false,
        mergeMessagesEnabled: false,
        independentAsrEnabled: false,
        independentAsrProviderPreference: 'auto',
        voiceInputResourceOptimizationEnabled: true,
      }),
    ],
    ['neko_noise_reduction', '0'],
    ['userLanguage', 'zh'],
  ]);
  const events = [];
  const subtitleCalls = [];
  const userLangCalls = [];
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
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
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
      userLanguage: 'zh',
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
      setUserLanguage(lang, options) {
        userLangCalls.push({ lang, options });
      },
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
    userLangCalls,
    getCalls,
    postCalls,
  };
}

test('app-settings refreshFromServer deduplicates revisions, updates ETag, and runs side effects', async () => {
  const env = createSettingsEnv([
    makeResponse(true, 200, '"conversation-settings-1"', {
      success: true,
      revision: 1,
      settings: {
        subtitleEnabled: false,
        userLanguage: 'zh',
        focusModeEnabled: false,
        mergeMessagesEnabled: false,
        independentAsrEnabled: false,
        independentAsrProviderPreference: 'auto',
        voiceInputResourceOptimizationEnabled: true,
      },
      decisions: {},
    }),
    makeResponse(true, 200, '"conversation-settings-2"', {
      success: true,
      revision: 2,
      settings: {
        subtitleEnabled: true,
        userLanguage: 'en',
        focusModeEnabled: true,
        mergeMessagesEnabled: true,
        independentAsrEnabled: false,
        independentAsrProviderPreference: 'faster_whisper',
        voiceInputResourceOptimizationEnabled: false,
      },
      decisions: {},
    }),
  ]);

  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(env.getCalls.length, 1);

  env.events.length = 0;
  env.subtitleCalls.length = 0;
  env.userLangCalls.length = 0;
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
  assert.equal(env.S.userLanguage, 'en');
  assert.equal(env.S.focusModeEnabled, true);
  assert.equal(env.S.independentAsrProviderPreference, 'faster_whisper');
  assert.equal(env.S.voiceInputResourceOptimizationEnabled, false);

  assert.deepEqual(JSON.parse(JSON.stringify(env.subtitleCalls)), [
    { enabled: true, options: { persist: false, source: 'server-settings-refresh' } },
  ]);
  assert.deepEqual(JSON.parse(JSON.stringify(env.userLangCalls)), [
    { lang: 'en', options: { persist: false, source: 'server-settings-refresh' } },
  ]);
  assert.ok(env.events.includes('neko:conversation-settings-hydrated'));
  assert.equal(env.S.independentAsrAuthoritative, true);
  assert.equal(env.S.voiceInputResourceOptimizationAuthoritative, true);
  assert.equal(env.S.independentAsrProviderPreferenceAuthoritative, true);

  // Repeat of revision 2 is deduplicated.
  const skippedRepeat = await env.mod.refreshFromServer({ revision: 2 });
  assert.equal(skippedRepeat, false);
  assert.equal(env.getCalls.length, 2);

  // Subsequent save sends updated ETag ("conversation-settings-2").
  env.S.mergeMessagesEnabled = false;
  await env.mod.syncSettingsToServer({ userInitiated: true });
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.postCalls[0].headers['If-Match'], '"conversation-settings-2"');
});

test('app-settings refreshFromServer uses bounded timeout so hung GET never stalls subsequent POSTs', async () => {
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ subtitleEnabled: false, focusModeEnabled: false })],
    ['neko_noise_reduction', '0'],
    ['userLanguage', 'zh'],
  ]);
  let getCount = 0;
  let postCount = 0;
  let abortedCount = 0;
  const scheduledCallbacks = [];

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type) { this.type = type; } },
    AbortController: class {
      constructor() { this.signal = { aborted: false }; }
      abort() { this.signal.aborted = true; abortedCount += 1; }
    },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      if (ms >= 5000) {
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
      // Second GET (from refreshFromServer) hangs forever unless bounded by timeout.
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

  // Subsequent POST chained onto _syncChainTail must still execute promptly.
  sandbox.window.appState.focusModeEnabled = true;
  await sandbox.window.appSettings.syncSettingsToServer({ userInitiated: true });
  assert.equal(postCount, 1);
});

test('app-settings refreshFromServer preserves pre-GET unconfirmed cross-window edits across repeated refreshes', async () => {
  const storageListeners = [];
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false })],
    ['neko_noise_reduction', '0'],
    ['userLanguage', 'zh'],
  ]);
  let getCount = 0;

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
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
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-4"', {
          success: true,
          revision: 4,
          settings: { subtitleEnabled: true, focusModeEnabled: true, mergeMessagesEnabled: true },
        }));
      }
      getCount += 1;
      if (getCount === 1) {
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false },
          decisions: {},
        }));
      }
      if (getCount === 2) {
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
          success: true,
          revision: 2,
          settings: { subtitleEnabled: true, focusModeEnabled: false, mergeMessagesEnabled: false },
          decisions: {},
        }));
      }
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-3"', {
        success: true,
        revision: 3,
        settings: { subtitleEnabled: true, focusModeEnabled: false, mergeMessagesEnabled: true },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false, settingsHydrated: false },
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

  // Sibling window edits focusModeEnabled=true (unconfirmed) BEFORE refreshFromServer starts.
  const crossWindowPayload = JSON.stringify({
    subtitleEnabled: false,
    focusModeEnabled: true,
    mergeMessagesEnabled: false,
    _sharedWriteMeta: { writerId: 'sibling-window', writeId: Date.now(), changedKeys: ['focusModeEnabled'] },
  });
  store.set('project_neko_settings', crossWindowPayload);
  for (const fn of storageListeners) {
    fn({ key: 'project_neko_settings', newValue: crossWindowPayload });
  }
  assert.equal(sandbox.window.appState.focusModeEnabled, true);

  // First refresh at rev 2 adopts subtitleEnabled=true and keeps unconfirmed focusModeEnabled=true.
  const ok1 = await sandbox.window.appSettings.refreshFromServer({ revision: 2 });
  assert.equal(ok1, true);
  assert.equal(sandbox.window.appState.subtitleEnabled, true);
  assert.equal(sandbox.window.appState.focusModeEnabled, true);

  // Second refresh at rev 3 (still unconfirmed on server) adopts mergeMessagesEnabled=true and STILL keeps focusModeEnabled=true.
  const ok2 = await sandbox.window.appSettings.refreshFromServer({ revision: 3 });
  assert.equal(ok2, true);
  assert.equal(sandbox.window.appState.mergeMessagesEnabled, true);
  assert.equal(sandbox.window.appState.focusModeEnabled, true);
});

test('app-settings refreshFromServer adopts newer server value over superseded confirmed cross-window write while preserving pending local edits', async () => {
  const storageListeners = [];
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false })],
    ['neko_noise_reduction', '0'],
    ['userLanguage', 'zh'],
  ]);
  let getCount = 0;

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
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
        // Fail POST so mergeMessagesEnabled remains an unconfirmed local pending edit.
        return Promise.resolve(makeResponse(false, 500, null, { success: false }));
      }
      getCount += 1;
      if (getCount === 1) {
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false },
          decisions: {},
        }));
      }
      // Newer server revision 5 superseded sibling window's confirmed rev-2 write (focusModeEnabled -> false).
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-5"', {
        success: true,
        revision: 5,
        settings: { subtitleEnabled: true, focusModeEnabled: false, mergeMessagesEnabled: false },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false, settingsHydrated: false },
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

  // Unconfirmed local edit on mergeMessagesEnabled (POST fails -> stays in _pendingSettingsKeys).
  sandbox.window.appState.mergeMessagesEnabled = true;
  await sandbox.window.appSettings.syncSettingsToServer({ userInitiated: true });

  // Sibling window wrote focusModeEnabled=true confirmed at older serverRevision 2.
  const siblingWriteId = Date.now();
  const confirmedSiblingPayload = JSON.stringify({
    subtitleEnabled: false,
    focusModeEnabled: true,
    mergeMessagesEnabled: true,
    _sharedWriteMeta: {
      writerId: 'sibling-window',
      writeId: siblingWriteId,
      changedKeys: ['focusModeEnabled'],
      knownKeyWrites: {
        focusModeEnabled: {
          writeId: siblingWriteId,
          writerId: 'sibling-window',
          confirmedRevision: 2,
        },
      },
    },
  });
  store.set('project_neko_settings', confirmedSiblingPayload);
  for (const fn of storageListeners) {
    fn({ key: 'project_neko_settings', newValue: confirmedSiblingPayload });
  }
  assert.equal(sandbox.window.appState.focusModeEnabled, true);

  // Server refresh at rev 5 must overwrite superseded confirmed focusModeEnabled (false),
  // adopt subtitleEnabled (true), AND keep unconfirmed pending mergeMessagesEnabled (true).
  const ok = await sandbox.window.appSettings.refreshFromServer({ revision: 5 });
  assert.equal(ok, true);
  assert.equal(sandbox.window.appState.subtitleEnabled, true);
  assert.equal(sandbox.window.appState.focusModeEnabled, false);
  assert.equal(sandbox.window.appState.mergeMessagesEnabled, true);
});

test('app-websocket handles conversation_settings_changed before turn gates with strict > ui_language_revision tracking', () => {
  const wsSource = fs.readFileSync(APP_WEBSOCKET_PATH, 'utf8');
  assert.match(wsSource, /let _lastAppliedUiLanguageRevision = null;/);
  assert.match(wsSource, /let _lastAppliedUiLanguageFallbackRevision = null;/);

  const avatarIdx = wsSource.indexOf("if (response.type === 'chat_avatar_changed')");
  const settingsIdx = wsSource.indexOf("if (response.type === 'conversation_settings_changed')");
  const gateIdx = wsSource.indexOf('suppressAssistantStreamUntilNextSession', avatarIdx);
  assert.ok(avatarIdx > 0, 'chat_avatar_changed handler must exist');
  assert.ok(settingsIdx > avatarIdx, 'conversation_settings_changed should sit right after chat_avatar_changed');
  assert.ok(gateIdx > settingsIdx, 'conversation_settings_changed must run before turn gates');

  // Preserve #4374 quad-surface handlers on main.
  assert.ok(wsSource.includes("if (response.type === 'task_outcome_stage')"), 'quad-surface task_outcome_stage must remain intact');
  assert.ok(wsSource.includes("if (response.type === 'task_outcome_commit')"), 'quad-surface task_outcome_commit must remain intact');

  const returnIdx = wsSource.indexOf('return;', settingsIdx);
  const block = wsSource.slice(settingsIdx, wsSource.indexOf('}', returnIdx) + 1);
  assert.match(block, /Number\.isInteger\(response\.ui_language_revision\)/);
  assert.match(block, /incomingUiLangRev > _lastAppliedUiLanguageRevision/);

  const appliedLangs = [];
  const refreshCalls = [];
  const handlerSandbox = {
    _lastAppliedUiLanguageRevision: null,
    _lastAppliedUiLanguageFallbackRevision: null,
    window: {
      appSettings: {
        refreshFromServer(resp) { refreshCalls.push(resp); },
      },
      changeLanguage(lng) { appliedLangs.push(lng); return Promise.resolve(); },
    },
    console: { warn() {} },
  };
  vm.createContext(handlerSandbox);
  const dispatch = vm.runInContext(`(function(response) {\n${block}\n})`, handlerSandbox);

  // Non-language conversation setting broadcast: refreshes settings only.
  dispatch({ type: 'conversation_settings_changed', revision: 4, changed_keys: ['subtitleEnabled'], ui_language: null });
  assert.equal(refreshCalls.length, 1);
  assert.deepEqual(appliedLangs, []);

  // Out-of-order delayed broadcasts with SAME conversation revision=5:
  // ui_language_revision=2 ('es') arrives first -> applies.
  dispatch({ type: 'conversation_settings_changed', revision: 5, changed_keys: ['ui.language'], ui_language: 'es', ui_language_revision: 2 });
  // Delayed older ui_language_revision=1 ('ja') -> ignored!
  dispatch({ type: 'conversation_settings_changed', revision: 5, changed_keys: ['ui.language'], ui_language: 'ja', ui_language_revision: 1 });
  // Duplicate ui_language_revision=2 ('ko') -> ignored (strict >)!
  dispatch({ type: 'conversation_settings_changed', revision: 5, changed_keys: ['ui.language'], ui_language: 'ko', ui_language_revision: 2 });
  // Newer ui_language_revision=3 ('en') -> applies!
  dispatch({ type: 'conversation_settings_changed', revision: 5, changed_keys: ['ui.language'], ui_language: 'en', ui_language_revision: 3 });

  assert.equal(refreshCalls.length, 5);
  assert.deepEqual(appliedLangs, ['es', 'en']);

  // Fallback path without ui_language_revision uses conversation revision monotonically.
  dispatch({ type: 'conversation_settings_changed', revision: 10, changed_keys: ['ui.language'], ui_language: 'pt' });
  dispatch({ type: 'conversation_settings_changed', revision: 9, changed_keys: ['ui.language'], ui_language: 'ru' });
  dispatch({ type: 'conversation_settings_changed', revision: 10, changed_keys: ['ui.language'], ui_language: 'zh-TW' });
  assert.deepEqual(appliedLangs, ['es', 'en', 'pt', 'zh-TW']);
});

test('avatar-ui-popup-config re-syncs open settings popup controls on hydrated event without leaking listeners', () => {
  const listeners = new Map();
  let styleUpdates = 0;
  const makeCheckbox = () => ({
    checked: false,
    updateStyle() { styleUpdates += 1; },
  });
  const checkboxes = {
    '#live2d-merge-messages': makeCheckbox(),
    '#live2d-focus-mode': makeCheckbox(),
    '#live2d-proactive-chat': makeCheckbox(),
    '#live2d-proactive-vision': makeCheckbox(),
    '#live2d-mouse-tracking-toggle': makeCheckbox(),
  };
  const popup = {
    id: 'live2d-popup-settings',
    isConnected: true,
    style: { display: 'none' },
    _hideTimeoutId: null,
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
      focusModeEnabled: false,
      proactiveChatEnabled: false,
      proactiveVisionEnabled: true,
      mouseTrackingEnabled: true,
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
  assert.ok(hydratedListeners && hydratedListeners.size >= 2);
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

  // Popup visible: show sync binds context and syncs checkboxes.
  popup.style.display = 'flex';
  onPopupShow2.call({ _getMouseTrackingState: () => false }, popup, 'settings');
  assert.equal(checkboxes['#live2d-merge-messages'].checked, true);
  assert.equal(checkboxes['#live2d-proactive-chat'].checked, true);
  assert.equal(checkboxes['#live2d-mouse-tracking-toggle'].checked, false);

  // Hydrated event while popup is open updates checkboxes (including inverted controls).
  sandbox.window.mergeMessagesEnabled = false;
  sandbox.window.focusModeEnabled = true;
  sandbox.window.proactiveChatEnabled = false;
  sandbox.window.proactiveVisionEnabled = false;
  fireHydrated();
  assert.equal(checkboxes['#live2d-merge-messages'].checked, false);
  // focus-mode checkbox is inverted in the popup config.
  assert.equal(checkboxes['#live2d-focus-mode'].checked, false);
  assert.equal(checkboxes['#live2d-proactive-chat'].checked, false);
  // proactive-vision is inverted (Privacy Mode ON when proactiveVisionEnabled is false).
  assert.equal(checkboxes['#live2d-proactive-vision'].checked, true);

  // Popup currently hiding (_hideTimeoutId truthy): hydrated event skips syncing.
  popup._hideTimeoutId = 123;
  sandbox.window.mergeMessagesEnabled = true;
  fireHydrated();
  assert.equal(checkboxes['#live2d-merge-messages'].checked, false);
});

function createI18nEnv({ isEditorPage = false, changeImpl } = {}) {
  const store = new Map();
  const listeners = new Map();
  const i18nEvents = new Map();
  const startedLoads = [];
  const committedLoads = [];

  const mockI18next = {
    language: 'zh-CN',
    isInitialized: true,
    use() { return this; },
    init(_opts, cb) { cb(null, (k) => k); },
    hasResourceBundle() { return true; },
    getResourceBundle() { return {}; },
    t(k) { return k; },
    on(ev, fn) {
      if (!i18nEvents.has(ev)) i18nEvents.set(ev, new Set());
      i18nEvents.get(ev).add(fn);
    },
    off(ev, fn) {
      if (i18nEvents.has(ev)) i18nEvents.get(ev).delete(fn);
    },
    async changeLanguage(lng) {
      startedLoads.push(lng);
      if (typeof changeImpl === 'function') {
        await changeImpl(lng);
      }
      this.language = lng;
      committedLoads.push(lng);
      for (const fn of (i18nEvents.get('languageChanged') || [])) {
        fn(lng);
      }
      return (k) => k;
    },
  };

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type) { this.type = type; } },
    HTMLImageElement: class {},
    MutationObserver: class { observe() {} disconnect() {} },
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
    navigator: { language: 'zh-CN' },
    fetch: () => Promise.resolve({ ok: true, json: async () => ({}) }),
    i18next: mockI18next,
    i18nextHttpBackend: {},
    i18nextBrowserLanguageDetector: {},
    document: {
      readyState: 'complete',
      documentElement: { lang: 'zh-CN' },
      body: { classList: { contains: (cls) => isEditorPage && cls === 'avatar-tool-editor-page' } },
      head: { appendChild() {} },
      querySelector() { return {}; },
      querySelectorAll() { return []; },
      createElement() { return {}; },
      addEventListener() {},
    },
  };
  sandbox.window = {
    i18next: mockI18next,
    i18nextHttpBackend: {},
    i18nextBrowserLanguageDetector: {},
    location: { search: '', pathname: '/' },
    navigator: sandbox.navigator,
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(I18N_PATH, 'utf8'), sandbox);
  return { sandbox, mockI18next, store, listeners, startedLoads, committedLoads };
}

test('i18n-i18next serializes overlapping changeLanguage calls so latest requested language always wins once', async () => {
  let releaseFirstLoad = null;
  const env = createI18nEnv({
    changeImpl: async (lng) => {
      if (lng === 'ja') {
        await new Promise((resolve) => { releaseFirstLoad = resolve; });
      }
    },
  });
  for (let i = 0; i < 6; i += 1) {
    await new Promise((r) => setImmediate(r));
  }
  assert.equal(typeof env.sandbox.window.changeLanguage, 'function');

  // Overlapping requests: slow 'ja', superseded 'en', superseded 'es', final 'en' (dedupes earlier 'en' too!).
  const pJa = env.sandbox.window.changeLanguage('ja');
  const pEn1 = env.sandbox.window.changeLanguage('en');
  const pEs = env.sandbox.window.changeLanguage('es');
  const pEn2 = env.sandbox.window.changeLanguage('en');

  assert.equal(typeof releaseFirstLoad, 'function');
  assert.deepEqual(env.startedLoads, ['ja']);

  releaseFirstLoad();
  await Promise.all([pJa, pEn1, pEs, pEn2]);

  assert.deepEqual(env.startedLoads, ['ja', 'en']);
  assert.deepEqual(env.committedLoads, ['ja', 'en']);
  assert.equal(env.mockI18next.language, 'en');
  assert.equal(env.store.get('i18nextLng'), 'en');
});

test('i18n-i18next shares serialized queue between window.changeLanguage and followCrossWindowLanguage and recovers from rejection', async () => {
  let releaseJa = null;
  let failOnce = true;
  const env = createI18nEnv({
    isEditorPage: true,
    changeImpl: async (lng) => {
      if (lng === 'ja') {
        await new Promise((resolve) => { releaseJa = resolve; });
        if (failOnce) {
          failOnce = false;
          throw new Error('network error loading ja');
        }
      }
    },
  });
  for (let i = 0; i < 6; i += 1) {
    await new Promise((r) => setImmediate(r));
  }

  const storageListeners = env.listeners.get('storage');
  assert.ok(storageListeners && storageListeners.size > 0);
  const fireStorage = (newValue) => {
    for (const fn of storageListeners) {
      fn({ key: 'i18nextLng', newValue });
    }
  };

  // Start slow 'ja' via window.changeLanguage; while in flight, sibling window broadcasts revert to 'zh-CN'
  // (which equals current pre-change i18next.language!) via storage event.
  const pJa = env.sandbox.window.changeLanguage('ja');
  assert.equal(typeof releaseJa, 'function');
  assert.deepEqual(env.startedLoads, ['ja']);

  // Must NOT short-circuit even though i18next.language is still 'zh-CN', because 'ja' is in flight.
  fireStorage('zh-CN');
  // And a subsequent storage event for 'ko' supersedes 'zh-CN'.
  fireStorage('ko');

  releaseJa();
  await assert.rejects(pJa, /network error loading ja/);
  for (let i = 0; i < 6; i += 1) {
    await new Promise((r) => setImmediate(r));
  }

  // Queue recovered from rejection, skipped superseded 'zh-CN', and applied final 'ko'!
  assert.deepEqual(env.startedLoads, ['ja', 'ko']);
  assert.deepEqual(env.committedLoads, ['ko']);
  assert.equal(env.mockI18next.language, 'ko');
  assert.equal(env.store.get('i18nextLng'), 'ko');
});

test('i18n-i18next followCrossWindowLanguage reverts to pre-change language when in-flight changeLanguage succeeds', async () => {
  let releaseJa = null;
  const env = createI18nEnv({
    isEditorPage: true,
    changeImpl: async (lng) => {
      if (lng === 'ja') {
        await new Promise((resolve) => { releaseJa = resolve; });
      }
    },
  });
  for (let i = 0; i < 6; i += 1) {
    await new Promise((r) => setImmediate(r));
  }

  const storageListeners = env.listeners.get('storage');
  const fireStorage = (newValue) => {
    for (const fn of storageListeners) {
      fn({ key: 'i18nextLng', newValue });
    }
  };

  // Initial language is 'zh-CN'; start slow switch to 'ja'.
  const pJa = env.sandbox.window.changeLanguage('ja');
  assert.equal(typeof releaseJa, 'function');
  assert.equal(env.mockI18next.language, 'zh-CN');

  // While 'ja' is still loading, another window switches back to 'zh-CN'.
  fireStorage('zh-CN');

  releaseJa();
  await pJa;
  for (let i = 0; i < 6; i += 1) {
    await new Promise((r) => setImmediate(r));
  }

  // 'ja' committed first, then the queued 'zh-CN' ran and won deterministically.
  assert.deepEqual(env.startedLoads, ['ja', 'zh-CN']);
  assert.deepEqual(env.committedLoads, ['ja', 'zh-CN']);
  assert.equal(env.mockI18next.language, 'zh-CN');
  assert.equal(env.store.get('i18nextLng'), 'zh-CN');
});

test('app-settings refreshFromServer with updated userLanguage does not trigger saveSettings or POST via subtitleBridge.setUserLanguage', async () => {
  const subtitleSource = fs.readFileSync(SUBTITLE_PATH, 'utf8');
  const commitStart = subtitleSource.indexOf('var userLanguageMutationSeq = 0;');
  const commitEnd = subtitleSource.indexOf('// 用户语言（懒加载', commitStart);
  assert.ok(commitStart >= 0 && commitEnd > commitStart);
  const commitFnSource = subtitleSource.slice(commitStart, commitEnd);

  const setLangStart = subtitleSource.indexOf('setUserLanguage: function(lang, options)');
  const setLangEnd = subtitleSource.indexOf('/** 供 app-chat.js / app-chat-adapter.js 在 isNewMessage', setLangStart);
  assert.ok(setLangStart >= 0 && setLangEnd > setLangStart);
  const setLangMethodSource = subtitleSource.slice(setLangStart, setLangEnd).replace(/,\s*$/, '');

  const env = createSettingsEnv([
    makeResponse(true, 200, '"conversation-settings-1"', {
      success: true,
      revision: 1,
      settings: {
        subtitleEnabled: false,
        userLanguage: 'zh',
        focusModeEnabled: false,
      },
      decisions: {},
    }),
    makeResponse(true, 200, '"conversation-settings-2"', {
      success: true,
      revision: 2,
      settings: {
        subtitleEnabled: false,
        userLanguage: 'ja',
        focusModeEnabled: false,
      },
      decisions: {},
    }),
  ]);

  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(env.getCalls.length, 1);

  const sharedCalls = [];
  const renderSources = [];
  let saveSettingsInvocations = 0;
  const origSaveSettings = env.mod.saveSettings;
  env.mod.saveSettings = function wrappedSaveSettings(...args) {
    saveSettingsInvocations += 1;
    return origSaveSettings.apply(this, args);
  };

  const subtitleSandbox = {
    userLanguage: 'zh',
    window: env.win,
    normalizeLanguageCode(code) {
      return String(code || 'zh').trim().toLowerCase();
    },
    applySharedSubtitleSettings(patch, opts) {
      sharedCalls.push({ patch, opts });
      return patch;
    },
    syncSettingsPanel() {},
    retranslateCurrentSubtitle() {},
    syncSubtitleRenderState(source) {
      renderSources.push(source);
    },
  };
  vm.createContext(subtitleSandbox);
  const realBridge = vm.runInContext(
    `${commitFnSource}\n({ ${setLangMethodSource} });`,
    subtitleSandbox
  );
  env.win.subtitleBridge.setUserLanguage = realBridge.setUserLanguage;

  env.postCalls.length = 0;
  saveSettingsInvocations = 0;

  // Server-hydrated refresh updating userLanguage from 'zh' -> 'ja' MUST NOT call saveSettings() or POST!
  const refreshed = await env.mod.refreshFromServer({ revision: 2 });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(refreshed, true);
  assert.equal(env.S.userLanguage, 'ja');
  assert.equal(subtitleSandbox.userLanguage, 'ja');
  assert.equal(saveSettingsInvocations, 0);
  assert.equal(env.postCalls.length, 0);
  assert.deepEqual(JSON.parse(JSON.stringify(sharedCalls)), [
    { patch: { userLanguage: 'ja' }, opts: { source: 'server-settings-refresh', persist: false } },
  ]);
  assert.deepEqual(renderSources, ['server-settings-refresh']);

  // Control: user-initiated call without options still persists and calls saveSettings().
  sharedCalls.length = 0;
  renderSources.length = 0;
  env.win.subtitleBridge.setUserLanguage('en');
  assert.equal(subtitleSandbox.userLanguage, 'en');
  assert.equal(saveSettingsInvocations, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(sharedCalls)), [
    { patch: { userLanguage: 'en' }, opts: { source: 'subtitle-bridge-language', persist: true } },
  ]);
  assert.deepEqual(renderSources, ['subtitle-bridge-language']);
});

test('app-settings stale initial boot GET does not trigger first-launch A/B proactiveChatInterval override after newer refreshFromServer', async () => {
  const store = new Map([
    ['_neko_first_launch_branch_pending', '1'],
    ['neko_noise_reduction', '0'],
    ['userLanguage', 'zh'],
  ]);
  let resolveInitialGet = null;
  let getCount = 0;
  const gateTimers = [];

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      if (ms >= 1000) {
        const id = gateTimers.length + 1;
        gateTimers.push(fn);
        return id;
      }
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout(id) {
      if (typeof id === 'number' && id > 0 && id <= gateTimers.length) {
        gateTimers[id - 1] = null;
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
        const body = JSON.parse(opts.body);
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-3"', {
          success: true,
          revision: 3,
          settings: body,
          decisions: {},
        }));
      }
      getCount += 1;
      if (getCount === 1) {
        // Slow initial boot GET that resolves with stale rev=0 and A/B branch after refreshFromServer completes.
        return new Promise((resolve) => { resolveInitialGet = resolve; });
      }
      // Newer refreshFromServer GET with rev=2 and explicit proactiveChatInterval=15.
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
        success: true,
        revision: 2,
        settings: {
          subtitleEnabled: true,
          proactiveChatInterval: 15,
        },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: {
      subtitleEnabled: false,
      userLanguage: 'zh',
      proactiveChatInterval: 15,
      settingsHydrated: false,
    },
    appConst: {
      DEFAULT_PROACTIVE_CHAT_INTERVAL: 15,
    },
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    scheduleProactiveChat() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
  };

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
  await new Promise((r) => setImmediate(r));
  assert.equal(getCount, 1);
  assert.equal(typeof resolveInitialGet, 'function');

  // Simulate _settingsGetGate timeout opening while the slow initial boot GET is still in flight.
  assert.ok(gateTimers.length >= 1);
  for (const fn of gateTimers.splice(0)) {
    if (typeof fn === 'function') fn();
  }

  // Newer live refresh advances _conversationSettingsRevision to 2 with proactiveChatInterval=15.
  const refreshed = await sandbox.window.appSettings.refreshFromServer({ revision: 2 });
  assert.equal(refreshed, true);
  assert.equal(sandbox.window.appState.subtitleEnabled, true);
  assert.equal(sandbox.window.appState.proactiveChatInterval, 15);

  // Now the slow initial boot GET resolves with stale revision=0 and A/B branch proactive_interval_40s.
  resolveInitialGet(makeResponse(true, 200, '"conversation-settings-0"', {
    success: true,
    revision: 0,
    settings: {},
    telemetryBranch: 'proactive_interval_40s',
    decisions: {},
  }));
  for (let i = 0; i < 6; i += 1) {
    await new Promise((r) => setImmediate(r));
  }

  // Must NOT overwrite proactiveChatInterval from 15 to 40!
  assert.equal(sandbox.window.appState.proactiveChatInterval, 15);
});

test('subtitle getUserLanguage does not overwrite a newer explicit setUserLanguage that landed during fetch', async () => {
  const subtitleSource = fs.readFileSync(SUBTITLE_PATH, 'utf8');
  const langBlockStart = subtitleSource.indexOf('var userLanguageMutationSeq = 0;');
  const langBlockEnd = subtitleSource.indexOf('// 当前 turn 的原始（未翻译）累积文本', langBlockStart);
  assert.ok(langBlockStart >= 0 && langBlockEnd > langBlockStart);
  const langBlockSource = subtitleSource.slice(langBlockStart, langBlockEnd);

  const setLangStart = subtitleSource.indexOf('setUserLanguage: function(lang, options)');
  const setLangEnd = subtitleSource.indexOf('/** 供 app-chat.js / app-chat-adapter.js 在 isNewMessage', setLangStart);
  assert.ok(setLangStart >= 0 && setLangEnd > setLangStart);
  const setLangMethodSource = subtitleSource.slice(setLangStart, setLangEnd).replace(/,\s*$/, '');

  function createSubtitleLangEnv(fetchImpl, cachedLocalLang) {
    const sharedCalls = [];
    const sandbox = {
      console: { warn() {}, log() {} },
      window: {},
      navigator: { language: 'en-US' },
      localStorage: {
        getItem(key) {
          return key === 'userLanguage' ? (cachedLocalLang || null) : null;
        },
      },
      fetch: fetchImpl,
      normalizeLanguageCode(code) {
        return String(code || 'zh').trim().toLowerCase().split('-')[0];
      },
      applySharedSubtitleSettings(patch, opts) {
        sharedCalls.push({ patch, opts });
        return patch;
      },
      syncSettingsPanel() {},
      retranslateCurrentSubtitle() {},
      syncSubtitleRenderState() {},
    };
    vm.createContext(sandbox);
    const api = vm.runInContext(
      `${langBlockSource}\n({ getUserLanguage, readUserLanguage: () => userLanguage, ${setLangMethodSource} });`,
      sandbox
    );
    return { api, sharedCalls };
  }

  // Case 1: slow /api/config/user_language returns stale 'zh' after explicit setUserLanguage('ja').
  let resolveFetch1 = null;
  const env1 = createSubtitleLangEnv(
    () => new Promise((resolve) => { resolveFetch1 = resolve; }),
    'ko'
  );
  const p1 = env1.api.getUserLanguage();
  assert.equal(typeof resolveFetch1, 'function');
  env1.api.setUserLanguage('ja', { persist: false, source: 'server-settings-refresh' });
  assert.equal(env1.api.readUserLanguage(), 'ja');

  resolveFetch1({ json: async () => ({ success: true, language: 'zh' }) });
  const result1 = await p1;
  assert.equal(result1, 'ja');
  assert.equal(env1.api.readUserLanguage(), 'ja');
  assert.deepEqual(JSON.parse(JSON.stringify(env1.sharedCalls)), [
    { patch: { userLanguage: 'ja' }, opts: { source: 'server-settings-refresh', persist: false } },
  ]);

  // Case 2: slow /api/config/user_language rejects after explicit setUserLanguage('es') -> must NOT fall back to cached 'ko'.
  let rejectFetch2 = null;
  const env2 = createSubtitleLangEnv(
    () => new Promise((_resolve, reject) => { rejectFetch2 = reject; }),
    'ko'
  );
  const p2 = env2.api.getUserLanguage();
  assert.equal(typeof rejectFetch2, 'function');
  env2.api.setUserLanguage('es', { persist: false, source: 'server-settings-refresh' });
  assert.equal(env2.api.readUserLanguage(), 'es');

  rejectFetch2(new Error('offline'));
  const result2 = await p2;
  assert.equal(result2, 'es');
  assert.equal(env2.api.readUserLanguage(), 'es');
  assert.deepEqual(JSON.parse(JSON.stringify(env2.sharedCalls)), [
    { patch: { userLanguage: 'es' }, opts: { source: 'server-settings-refresh', persist: false } },
  ]);
});

test('app-settings deletes periodic setInterval blind sync and coalesces change-driven debounced saves with flush support', async () => {
  const intervals = [];
  const debounceTimers = [];
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false })],
  ]);
  const postCalls = [];
  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
    setInterval(fn, ms) { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval() {},
    setTimeout(fn, ms) {
      if (ms < 1000) {
        const entry = { fn, ms, cleared: false };
        debounceTimers.push(entry);
        return { _debounceEntry: entry, unref() {} };
      }
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout(handle) {
      if (handle && handle._debounceEntry) {
        handle._debounceEntry.cleared = true;
      } else {
        clearTimeout(handle);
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
        const body = JSON.parse(opts.body);
        postCalls.push(body);
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
          success: true,
          revision: 2,
          settings: body,
          decisions: {},
        }));
      }
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
        success: true,
        revision: 1,
        settings: { subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { subtitleEnabled: false, focusModeEnabled: false, mergeMessagesEnabled: false, settingsHydrated: false },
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

  assert.equal(intervals.length, 0, 'no periodic setInterval may be registered by app-settings.js');
  assert.equal(typeof sandbox.window.appSettings.scheduleDebouncedSave, 'function');
  assert.equal(typeof sandbox.window.appSettings.flushDebouncedSave, 'function');
  assert.equal(typeof sandbox.window.appSettings.cancelDebouncedSave, 'function');

  // Coalesce rapid debounced edits into one POST via flushDebouncedSave().
  sandbox.window.appState.focusModeEnabled = true;
  sandbox.window.appSettings.scheduleDebouncedSave({ debounceMs: 120 });
  sandbox.window.appState.mergeMessagesEnabled = true;
  sandbox.window.appSettings.scheduleDebouncedSave({ debounceMs: 120 });
  assert.equal(postCalls.length, 0);
  assert.equal(debounceTimers.filter((t) => !t.cleared).length, 1);
  assert.equal(sandbox.window.appSettings.flushDebouncedSave(), true);
  assert.equal(sandbox.window.appSettings.flushDebouncedSave(), false);
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 1);
  assert.equal(postCalls[0].focusModeEnabled, true);
  assert.equal(postCalls[0].mergeMessagesEnabled, true);
});

test('app-settings retries failed pending POSTs with bounded backoff and on online recovery without arming setInterval', async () => {
  const intervals = [];
  const retryTimers = [];
  const onlineListeners = [];
  const postCalls = [];
  let postBehavior = () => Promise.reject(new Error('offline'));
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ proactiveVisionEnabled: true, focusModeEnabled: false })],
  ]);

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
    setInterval(fn, ms) { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval() {},
    setTimeout(fn, ms) {
      if (ms === 4000 || ms === 12000 || ms === 30000) {
        const entry = { fn, ms, cleared: false };
        retryTimers.push(entry);
        return { _retryEntry: entry, unref() {} };
      }
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout(handle) {
      if (handle && handle._retryEntry) {
        handle._retryEntry.cleared = true;
      } else {
        clearTimeout(handle);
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
        const body = JSON.parse(opts.body);
        postCalls.push(body);
        return postBehavior(body);
      }
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
        success: true,
        revision: 1,
        settings: { proactiveVisionEnabled: true, focusModeEnabled: false },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { proactiveVisionEnabled: true, focusModeEnabled: false, settingsHydrated: false },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    scheduleProactiveChat() {},
    addEventListener(type, fn) {
      if (type === 'online') onlineListeners.push(fn);
    },
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(intervals.length, 0);
  assert.equal(onlineListeners.length, 1);

  // Triggering online when nothing is pending must NOT issue any POST.
  onlineListeners[0]();
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 0);

  // User revokes vision consent (enables privacy mode) while offline -> POST fails and schedules bounded retry #1 (4000ms).
  sandbox.window.appState.proactiveVisionEnabled = false;
  sandbox.window.appSettings.saveSettings();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 1);
  assert.equal(postCalls[0].proactiveVisionEnabled, false);
  assert.equal(retryTimers.length, 1);
  assert.equal(retryTimers[0].ms, 4000);

  // Fire all 3 bounded backoff retries while still offline -> stops scheduling after 3rd retry (4s, 12s, 30s).
  retryTimers[0].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 2);
  assert.equal(retryTimers.length, 2);
  assert.equal(retryTimers[1].ms, 12000);

  retryTimers[1].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 3);
  assert.equal(retryTimers.length, 3);
  assert.equal(retryTimers[2].ms, 30000);

  retryTimers[2].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 4);
  assert.equal(retryTimers.length, 3, 'backoff retries must stay strictly bounded');

  // Connection returns -> 'online' listener flushes the still-pending privacy revocation to the server!
  postBehavior = (body) => Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
    success: true,
    revision: 2,
    settings: body,
    decisions: {},
  }));
  onlineListeners[0]();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 5);
  assert.equal(postCalls[4].proactiveVisionEnabled, false);

  // After confirmation, another 'online' event sends nothing.
  onlineListeners[0]();
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 5);
});

test('app-settings protects queued debounced user edits from in-flight boot GET and does not let skipServerSync cancel queued server sync', async () => {
  const debounceTimers = [];
  const postCalls = [];
  let resolveBootGet;
  let getCount = 0;
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ mergeMessagesEnabled: false, focusModeEnabled: false, slopFilterEnabled: false })],
  ]);

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      if (ms < 1000) {
        const entry = { fn, ms, cleared: false };
        debounceTimers.push(entry);
        return { _debounceEntry: entry, unref() {} };
      }
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout(handle) {
      if (handle && handle._debounceEntry) {
        handle._debounceEntry.cleared = true;
      } else {
        clearTimeout(handle);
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
        const body = JSON.parse(opts.body);
        postCalls.push(body);
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-3"', {
          success: true,
          revision: 3,
          settings: body,
          decisions: {},
        }));
      }
      getCount += 1;
      if (getCount === 1) {
        return new Promise((resolve) => { resolveBootGet = resolve; });
      }
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
        success: true,
        revision: 2,
        settings: { mergeMessagesEnabled: true, focusModeEnabled: true, slopFilterEnabled: false },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { mergeMessagesEnabled: false, focusModeEnabled: false, slopFilterEnabled: false, settingsHydrated: false },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    scheduleProactiveChat() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);

  // Part 1: User edits mergeMessagesEnabled=true and queues a debounced save BEFORE boot GET lands.
  sandbox.window.appState.mergeMessagesEnabled = true;
  sandbox.window.appSettings.scheduleDebouncedSave({ debounceMs: 250 });
  assert.equal(debounceTimers.length, 1);

  // Boot GET returns stale mergeMessagesEnabled:false and server focusModeEnabled:true before debounce fires.
  resolveBootGet(makeResponse(true, 200, '"conversation-settings-1"', {
    success: true,
    revision: 1,
    settings: { mergeMessagesEnabled: false, focusModeEnabled: true, slopFilterEnabled: false },
    decisions: {},
  }));
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  // Queued user edit was protected while untouched field hydrated from server, and the merge writeback persisted both.
  assert.equal(sandbox.window.appState.mergeMessagesEnabled, true);
  assert.equal(sandbox.window.appState.focusModeEnabled, true);
  assert.equal(postCalls.length, 1);
  assert.equal(postCalls[0].mergeMessagesEnabled, true);
  assert.equal(postCalls[0].focusModeEnabled, true);

  // Part 2: User edits slopFilterEnabled=true and queues a debounced server save; before timer fires,
  // refreshFromServer() merges rev 2 and invokes saveSettings({ skipServerSync: true, serverMerged: true }).
  sandbox.window.appState.slopFilterEnabled = true;
  sandbox.window.slopFilterEnabled = true;
  sandbox.window.appSettings.scheduleDebouncedSave({ debounceMs: 250 });
  const queuedTimer = debounceTimers[debounceTimers.length - 1];
  assert.equal(queuedTimer.cleared, false);

  await sandbox.window.appSettings.refreshFromServer({ revision: 2 });
  assert.equal(sandbox.window.appState.slopFilterEnabled, true);
  assert.equal(queuedTimer.cleared, false, 'skipServerSync save must not cancel a queued server write');
  assert.equal(postCalls.length, 1);

  // Firing the queued debounced timer now sends slopFilterEnabled=true to the server!
  queuedTimer.fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 2);
  assert.equal(postCalls[1].slopFilterEnabled, true);
});

test('cross-window storage listener enforces per-key hydration barrier so an unhydrated window edit never overwrites a hydrated peer with boot defaults', async () => {
  function makeWindowInstance(bootGetPromise) {
    const storage = new Map();
    const listeners = [];
    const writes = [];
    const sandbox = {
      console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
      setInterval() { return 0; },
      clearInterval() {},
      setTimeout(fn, ms) {
        const t = setTimeout(fn, ms);
        if (t && typeof t.unref === 'function') t.unref();
        return t;
      },
      clearTimeout,
      localStorage: {
        getItem(k) { return storage.has(k) ? storage.get(k) : null; },
        setItem(k, v) {
          storage.set(k, String(v));
          if (k === 'project_neko_settings') writes.push(String(v));
        },
        removeItem(k) { storage.delete(k); },
      },
      document: { getElementById() { return null; } },
      fetch(_url, opts) {
        if (opts && opts.method === 'POST') {
          return Promise.resolve(makeResponse(false, 503, null, { success: false }));
        }
        return bootGetPromise;
      },
    };
    sandbox.window = {
      appState: { mergeMessagesEnabled: false, focusModeEnabled: false, slopFilterEnabled: false, settingsHydrated: false },
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (type === 'storage') listeners.push(fn);
      },
      removeEventListener() {},
      dispatchEvent() { return true; },
    };
    vm.createContext(sandbox);
    vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
    return {
      win: sandbox.window,
      S: sandbox.window.appState,
      mod: sandbox.window.appSettings,
      lastWrite: () => writes[writes.length - 1],
      fireStorage: (raw) => listeners.forEach((fn) => fn({ key: 'project_neko_settings', newValue: raw })),
    };
  }

  // Window B hydrates mergeMessagesEnabled:true from server (no local write token for mergeMessagesEnabled).
  const winB = makeWindowInstance(Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
    success: true,
    revision: 1,
    settings: { mergeMessagesEnabled: true, focusModeEnabled: false, slopFilterEnabled: false },
    decisions: {},
  })));
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(winB.S.mergeMessagesEnabled, true);

  // Window A has NEVER finished boot GET (boot GET stays pending -> serverMerged=false).
  const winA = makeWindowInstance(new Promise(() => {}));
  winA.S.focusModeEnabled = true;
  winA.win.focusModeEnabled = true;
  winA.mod.saveSettings();
  const payload1 = winA.lastWrite();
  assert.equal(JSON.parse(payload1)._sharedWriteMeta.serverMerged, false);
  assert.equal(JSON.parse(payload1).mergeMessagesEnabled, false);

  // Window B receives Window A's snapshot: adopts explicit focusModeEnabled=true, keeps hydrated mergeMessagesEnabled=true!
  winB.fireStorage(payload1);
  assert.equal(winB.S.focusModeEnabled, true);
  assert.equal(winB.S.mergeMessagesEnabled, true);

  // Even after a second edit in Window A (where S.settingsHydrated is now true, but serverMerged is still false),
  // Window A's incidental boot default mergeMessagesEnabled:false still cannot clobber Window B.
  winA.S.slopFilterEnabled = true;
  winA.win.slopFilterEnabled = true;
  winA.mod.saveSettings();
  const payload2 = winA.lastWrite();
  assert.equal(JSON.parse(payload2)._sharedWriteMeta.hydrated, true);
  assert.equal(JSON.parse(payload2)._sharedWriteMeta.serverMerged, false);
  winB.fireStorage(payload2);
  assert.equal(winB.S.slopFilterEnabled, true);
  assert.equal(winB.S.mergeMessagesEnabled, true);
});

test('scheduleDebouncedSave merges queued options without losing explicitSharedKeys/serverAuthoritativeKeys and flushes on pagehide', async () => {
  const debounceTimers = [];
  const pagehideListeners = [];
  const writes = [];
  const postCalls = [];
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ mergeMessagesEnabled: false, focusModeEnabled: false })],
  ]);

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      if (ms < 1000) {
        const entry = { fn, ms, cleared: false };
        debounceTimers.push(entry);
        return { _debounceEntry: entry, unref() {} };
      }
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout(handle) {
      if (handle && handle._debounceEntry) {
        handle._debounceEntry.cleared = true;
      } else {
        clearTimeout(handle);
      }
    },
    localStorage: {
      getItem(k) { return store.has(k) ? store.get(k) : null; },
      setItem(k, v) {
        store.set(k, String(v));
        if (k === 'project_neko_settings') writes.push(JSON.parse(String(v)));
      },
      removeItem(k) { store.delete(k); },
    },
    document: { getElementById() { return null; } },
    fetch(_url, opts) {
      if (opts && opts.method === 'POST') {
        const body = JSON.parse(opts.body);
        postCalls.push(body);
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
          success: true,
          revision: 2,
          settings: body,
          decisions: {},
        }));
      }
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
        success: true,
        revision: 1,
        settings: { mergeMessagesEnabled: false, focusModeEnabled: false },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { mergeMessagesEnabled: false, focusModeEnabled: false, settingsHydrated: false },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    scheduleProactiveChat() {},
    addEventListener(type, fn) {
      if (type === 'pagehide') pagehideListeners.push(fn);
    },
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(pagehideListeners.length, 1);

  // Queue two debounced saves with distinct explicitSharedKeys & serverAuthoritativeKeys.
  sandbox.window.appState.focusModeEnabled = true;
  sandbox.window.appSettings.scheduleDebouncedSave({
    debounceMs: 250,
    explicitSharedKeys: ['focusModeEnabled'],
    serverAuthoritativeKeys: ['focusModeEnabled'],
  });
  sandbox.window.appState.mergeMessagesEnabled = true;
  sandbox.window.appSettings.scheduleDebouncedSave({
    debounceMs: 250,
    explicitSharedKeys: ['mergeMessagesEnabled'],
    serverAuthoritativeKeys: ['mergeMessagesEnabled'],
  });

  // Trigger pagehide before timer fires -> flushes immediately with union of options!
  pagehideListeners[0]();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(postCalls.length, 1);
  assert.equal(postCalls[0].focusModeEnabled, true);
  assert.equal(postCalls[0].mergeMessagesEnabled, true);
  const lastMeta = writes.at(-1)._sharedWriteMeta;
  assert.ok(lastMeta.changedKeys.includes('focusModeEnabled'));
  assert.ok(lastMeta.changedKeys.includes('mergeMessagesEnabled'));
  assert.ok(lastMeta.serverAuthoritativeKeys.includes('focusModeEnabled'));
  assert.ok(lastMeta.serverAuthoritativeKeys.includes('mergeMessagesEnabled'));
});

test('debounced save preserves pre-edit baseline for fresh optimization/vision choices and boot GET writeback merges queued ASR decision', async () => {
  // Probe A & B: debounced save must not roll _settingsBaseline early.
  {
    const store = new Map([
      ['project_neko_settings', JSON.stringify({
        voiceInputResourceOptimizationEnabled: true,
        proactiveVisionEnabled: false,
      })],
    ]);
    const writes = [];
    const sandbox = {
      console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
      setInterval() { return 0; },
      clearInterval() {},
      setTimeout(fn, ms) {
        if (ms < 1000) return { _fn: fn, unref() {} };
        const t = setTimeout(fn, ms);
        if (t && typeof t.unref === 'function') t.unref();
        return t;
      },
      clearTimeout() {},
      localStorage: {
        getItem(k) { return store.has(k) ? store.get(k) : null; },
        setItem(k, v) {
          store.set(k, String(v));
          if (k === 'project_neko_settings') writes.push(JSON.parse(String(v)));
        },
        removeItem(k) { store.delete(k); },
      },
      document: { getElementById() { return null; } },
      fetch(_url, opts) {
        if (opts && opts.method === 'POST') {
          return Promise.resolve(makeResponse(false, 503, null, { success: false }));
        }
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
          success: true,
          revision: 1,
          settings: { voiceInputResourceOptimizationEnabled: true, proactiveVisionEnabled: false },
          decisions: {},
        }));
      },
    };
    sandbox.window = {
      appState: { voiceInputResourceOptimizationEnabled: true, proactiveVisionEnabled: false, settingsHydrated: false },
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

    // Probe A: debounced optimization flip still stamps optimizationDecisionPendingSync: true on flush.
    sandbox.window.appState.voiceInputResourceOptimizationEnabled = false;
    sandbox.window.appSettings.saveSettings({ debounce: true, debounceMs: 250 });
    sandbox.window.appSettings.flushDebouncedSave();
    assert.equal(writes.at(-1)._sharedWriteMeta.optimizationDecisionPendingSync, true);

    // Probe B: sibling wrote an unseen vision revocation to localStorage, then user explicitly enables vision via debounced save + flush.
    const sibWriteId = Date.now() + 500;
    store.set('project_neko_settings', JSON.stringify({
      voiceInputResourceOptimizationEnabled: false,
      proactiveVisionEnabled: false,
      _sharedWriteMeta: {
        writerId: 'sibling-win',
        writeId: sibWriteId,
        changedKeys: ['proactiveVisionEnabled'],
        hydrated: true,
        serverMerged: true,
        knownKeyWrites: { proactiveVisionEnabled: { writeId: sibWriteId, writerId: 'sibling-win' } },
      },
    }));
    sandbox.window.appState.proactiveVisionEnabled = true;
    sandbox.window.proactiveVisionEnabled = true;
    sandbox.window.appSettings.saveSettings({ debounce: true, debounceMs: 250 });
    sandbox.window.appSettings.flushDebouncedSave();
    assert.equal(sandbox.window.appState.proactiveVisionEnabled, true, 'explicit debounced vision enable must not be reverted by unseen sibling revocation');
  }

  // REPRO_2: boot GET writeback (serverMerged: true, without skipServerSync) must merge queued debounced ASR edit options instead of dropping changedKeys/asrDecision.
  {
    let resolveBootGet;
    const writes = [];
    const postReqs = [];
    const store = new Map([
      ['project_neko_settings', JSON.stringify({ independentAsrEnabled: false, proactiveNewsChatEnabled: false })],
    ]);
    const sandbox = {
      console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
      setInterval() { return 0; },
      clearInterval() {},
      setTimeout(fn, ms) {
        if (ms < 1000) return { _fn: fn, unref() {} };
        const t = setTimeout(fn, ms);
        if (t && typeof t.unref === 'function') t.unref();
        return t;
      },
      clearTimeout() {},
      localStorage: {
        getItem(k) { return store.has(k) ? store.get(k) : null; },
        setItem(k, v) {
          store.set(k, String(v));
          if (k === 'project_neko_settings') writes.push(JSON.parse(String(v)));
        },
        removeItem(k) { store.delete(k); },
      },
      document: { getElementById() { return null; } },
      fetch(_url, opts) {
        if (opts && opts.method === 'POST') {
          postReqs.push({ headers: opts.headers, body: JSON.parse(opts.body) });
          return Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
            success: true,
            revision: 2,
            settings: JSON.parse(opts.body),
            decisions: {},
          }));
        }
        return new Promise((resolve) => { resolveBootGet = resolve; });
      },
    };
    sandbox.window = {
      appState: { independentAsrEnabled: false, proactiveNewsChatEnabled: false, settingsHydrated: false },
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      scheduleProactiveChat() {},
      addEventListener() {},
      removeEventListener() {},
      dispatchEvent() { return true; },
    };
    vm.createContext(sandbox);
    vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);

    sandbox.window.appState.independentAsrEnabled = true;
    sandbox.window.appSettings.saveSettings({ debounce: true, debounceMs: 250 });

    resolveBootGet(makeResponse(true, 200, '"conversation-settings-1"', {
      success: true,
      revision: 1,
      settings: { independentAsrEnabled: false, proactiveNewsChatEnabled: true },
      decisions: {},
    }));
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));

    const lastMeta = writes.at(-1)._sharedWriteMeta;
    assert.ok(lastMeta.changedKeys.includes('independentAsrEnabled'), 'merged writeback must preserve queued ASR changedKey');
    assert.equal(lastMeta.asrDecision && lastMeta.asrDecision.value, true, 'merged writeback must mint asrDecision tuple');
    assert.equal(postReqs.length, 1);
    assert.ok(postReqs[0].headers['X-Conversation-Settings-ASR-Decision'], 'POST must carry ASR decision header');
  }
});

test('failed retry state clears on cross-window supersede, never races debounced edits or in-flight retries, and respects store alias pending', async () => {
  const retryTimers = [];
  const onlineListeners = [];
  const visibilityListeners = [];
  const storageListeners = [];
  const localWrites = [];
  const pendingPosts = [];
  const store = new Map([
    ['project_neko_settings', JSON.stringify({ focusModeEnabled: false, mergeMessagesEnabled: false })],
  ]);
  let failPost = true;
  let pendingStoreKeys = new Set();

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      if (ms === 4000 || ms === 12000 || ms === 30000) {
        const entry = { fn, ms, cleared: false };
        retryTimers.push(entry);
        return { _retryEntry: entry, unref() {} };
      }
      if (ms < 1000) {
        return { _debounce: true, unref() {} };
      }
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout(handle) {
      if (handle && handle._retryEntry) handle._retryEntry.cleared = true;
      else if (handle && !handle._debounce) clearTimeout(handle);
    },
    localStorage: {
      getItem(k) { return store.has(k) ? store.get(k) : null; },
      setItem(k, v) {
        store.set(k, String(v));
        if (k === 'project_neko_settings') localWrites.push(String(v));
      },
      removeItem(k) { store.delete(k); },
    },
    document: {
      visibilityState: 'visible',
      getElementById() { return null; },
      addEventListener(type, fn) { if (type === 'visibilitychange') visibilityListeners.push(fn); },
    },
    fetch(_url, opts) {
      if (opts && opts.method === 'POST') {
        const body = JSON.parse(opts.body);
        if (failPost) {
          return Promise.reject(new Error('offline'));
        }
        return new Promise((resolve) => {
          pendingPosts.push({ body, resolve });
        });
      }
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
        success: true,
        revision: 1,
        settings: { focusModeEnabled: false, mergeMessagesEnabled: false },
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: { focusModeEnabled: false, mergeMessagesEnabled: false, settingsHydrated: false },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    NekoSettingsStore: { isPending: (k) => pendingStoreKeys.has(k) },
    scheduleProactiveChat() {},
    addEventListener(type, fn) {
      if (type === 'online') onlineListeners.push(fn);
      if (type === 'storage') storageListeners.push(fn);
    },
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  // Probe C: failed POST schedules retry timer; sibling supersedes all pending keys via storage -> clears timer & failed state!
  sandbox.window.appState.focusModeEnabled = true;
  sandbox.window.appSettings.saveSettings();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(retryTimers.length, 1);
  assert.equal(retryTimers[0].cleared, false);

  const sibWriteId = Date.now() + 1000;
  const sibRaw = JSON.stringify({
    focusModeEnabled: false,
    mergeMessagesEnabled: false,
    _sharedWriteMeta: {
      writerId: 'sibling-b',
      writeId: sibWriteId,
      changedKeys: ['focusModeEnabled'],
      hydrated: true,
      serverMerged: true,
      knownKeyWrites: { focusModeEnabled: { writeId: sibWriteId, writerId: 'sibling-b' } },
    },
  });
  storageListeners.forEach((fn) => fn({ key: 'project_neko_settings', newValue: sibRaw }));
  assert.equal(retryTimers[0].cleared, true, 'superseding all pending keys must clear failed retry timer');

  // Queueing a new debounced edit must NOT be bypassed by stale retry or online/visibilitychange!
  failPost = false;
  const writesBefore = localWrites.length;
  sandbox.window.appState.mergeMessagesEnabled = true;
  sandbox.window.appSettings.saveSettings({ debounce: true, debounceMs: 250 });
  onlineListeners.forEach((fn) => fn());
  visibilityListeners.forEach((fn) => fn());
  await new Promise((r) => setImmediate(r));
  assert.equal(pendingPosts.length, 0, 'online/visibilitychange must not bypass a queued debounced save');
  assert.equal(localWrites.length, writesBefore);
  sandbox.window.appSettings.cancelDebouncedSave();

  // REPRO_3: While retry #1 is in flight, visibilitychange must NOT queue a redundant retry #2.
  failPost = true;
  sandbox.window.appState.focusModeEnabled = true;
  sandbox.window.appSettings.saveSettings();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  failPost = false;
  onlineListeners.forEach((fn) => fn());
  await new Promise((r) => setImmediate(r));
  assert.equal(pendingPosts.length, 1);
  visibilityListeners.forEach((fn) => fn());
  await new Promise((r) => setImmediate(r));
  pendingPosts[0].resolve(makeResponse(true, 200, '"conversation-settings-2"', {
    success: true,
    revision: 2,
    settings: pendingPosts[0].body,
    decisions: {},
  }));
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(pendingPosts.length, 1, 'visibilitychange during in-flight retry must not enqueue a duplicate full POST');

  // Alias symmetry: pending 'allowInterrupt' in NekoSettingsStore blocks cross-window overwrite of focusModeEnabled.
  pendingStoreKeys = new Set(['allowInterrupt']);
  const aliasWriteId = Date.now() + 2000;
  storageListeners.forEach((fn) => fn({
    key: 'project_neko_settings',
    newValue: JSON.stringify({
      focusModeEnabled: false,
      _sharedWriteMeta: {
        writerId: 'sibling-c',
        writeId: aliasWriteId,
        changedKeys: ['focusModeEnabled'],
        hydrated: true,
        serverMerged: true,
        knownKeyWrites: { focusModeEnabled: { writeId: aliasWriteId, writerId: 'sibling-c' } },
      },
    }),
  }));
  assert.equal(sandbox.window.appState.focusModeEnabled, true, 'pending allowInterrupt must protect focusModeEnabled from cross-window overwrite');
});

function createTutorialRetryEnv({ initialSettings, postHandler } = {}) {
  const settingsInit = Object.assign(
    { proactiveVisionEnabled: true, focusModeEnabled: false, mergeMessagesEnabled: false },
    initialSettings || {}
  );
  const intervals = [];
  const retryTimers = [];
  const onlineListeners = [];
  const storageListeners = [];
  const tutorialSuppressedListeners = [];
  const postCalls = [];
  const store = new Map([
    ['project_neko_settings', JSON.stringify(settingsInit)],
  ]);
  let tutorialActive = false;
  let currentPostHandler = postHandler || (() => Promise.reject(new Error('offline')));
  let persistenceBridge = null;

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
    setInterval(fn, ms) { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval() {},
    setTimeout(fn, ms) {
      const entry = { fn, ms, cleared: false, fired: false };
      if (ms === 4000 || ms === 12000 || ms === 30000) {
        retryTimers.push(entry);
      }
      return { _timerEntry: entry, unref() {} };
    },
    clearTimeout(handle) {
      if (handle && handle._timerEntry) {
        handle._timerEntry.cleared = true;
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
        const body = JSON.parse(opts.body);
        postCalls.push(body);
        return currentPostHandler(body);
      }
      return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
        success: true,
        revision: 1,
        settings: Object.assign({}, settingsInit),
        decisions: {},
      }));
    },
  };
  sandbox.window = {
    appState: Object.assign({}, settingsInit, { settingsHydrated: false }),
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    NekoSettingsStore: {
      bindPersistenceBridge(bridge) { persistenceBridge = bridge; },
    },
    NekoHomeTutorialFeatureController: {
      isActive() { return tutorialActive; },
    },
    scheduleProactiveChat() {},
    addEventListener(type, fn) {
      if (type === 'online') onlineListeners.push(fn);
      if (type === 'storage') storageListeners.push(fn);
      if (type === 'neko:home-tutorial-features-suppressed') tutorialSuppressedListeners.push(fn);
    },
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_SETTINGS_PATH, 'utf8'), sandbox);

  const flush = async () => {
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
  };

  return {
    S: sandbox.window.appState,
    win: sandbox.window,
    mod: sandbox.window.appSettings,
    intervals,
    retryTimers,
    onlineListeners,
    storageListeners,
    tutorialSuppressedListeners,
    postCalls,
    flush,
    getPendingKeys: () => (persistenceBridge ? Array.from(persistenceBridge.getPendingPersistenceKeys()) : []),
    activeRetryTimers: () => retryTimers.filter((t) => !t.cleared && !t.fired),
    fireTutorialSuppressed(detail) {
      tutorialSuppressedListeners.forEach((fn) => fn({ detail }));
    },
    fireRetryTimer(entry) {
      assert.equal(entry.cleared, false, 'retry timer must not be cleared before firing');
      assert.equal(entry.fired, false, 'retry timer must not be fired twice');
      entry.fired = true;
      entry.fn();
    },
    setTutorialActive(active) { tutorialActive = !!active; },
    setPostHandler(fn) { currentPostHandler = fn; },
  };
}

test('app-settings reschedules failed sync retry when tutorial suppression skips a retry and persists once tutorial ends', async () => {
  const env = createTutorialRetryEnv();
  await env.flush();

  assert.equal(env.intervals.length, 0);

  // Initial user edit fails POST -> arms bounded retry #1 (4000ms).
  env.S.proactiveVisionEnabled = false;
  env.mod.saveSettings();
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.postCalls[0].proactiveVisionEnabled, false);
  assert.deepEqual(env.getPendingKeys(), ['proactiveVisionEnabled']);
  assert.equal(env.retryTimers.length, 1);
  assert.equal(env.retryTimers[0].ms, 4000);
  assert.equal(env.activeRetryTimers().length, 1);

  // Tutorial becomes active before retry #1 fires (even though backend is now healthy).
  env.setTutorialActive(true);
  env.setPostHandler((body) => Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
    success: true,
    revision: 2,
    settings: body,
    decisions: {},
  })));

  // Retry #1 hits tutorial suppression and returns early without POST, but MUST reschedule retry #2 (12000ms).
  env.fireRetryTimer(env.retryTimers[0]);
  await env.flush();
  assert.equal(env.postCalls.length, 1, 'tutorial suppression must skip POST during active tutorial');
  assert.deepEqual(env.getPendingKeys(), ['proactiveVisionEnabled']);
  assert.equal(env.retryTimers.length, 2, 'tutorial-skipped retry with pending failed edit must reschedule next backoff timer');
  assert.equal(env.retryTimers[1].ms, 12000);
  assert.equal(env.activeRetryTimers().length, 1, 'only one retry timer may be armed at a time');

  // Tutorial ends -> retry #2 sends POST, persists the pending edit, and clears retry state.
  env.setTutorialActive(false);
  env.fireRetryTimer(env.retryTimers[1]);
  await env.flush();
  assert.equal(env.postCalls.length, 2);
  assert.equal(env.postCalls[1].proactiveVisionEnabled, false);
  assert.deepEqual(env.getPendingKeys(), []);
  assert.equal(env.retryTimers.length, 2, 'successful persistence must not arm another retry timer');
  assert.equal(env.activeRetryTimers().length, 0);

  // Subsequent online event after confirmation must not send anything.
  env.onlineListeners[0]();
  await env.flush();
  assert.equal(env.postCalls.length, 2);
});

test('app-settings does not reschedule retry when tutorial suppression hits with no pending changes or no prior failed sync', async () => {
  const env = createTutorialRetryEnv();
  await env.flush();

  // Case 1: Direct retry call while tutorial is active and nothing is pending -> no timer scheduled.
  env.setTutorialActive(true);
  await env.mod.syncSettingsToServer({ isRetry: true });
  assert.deepEqual(env.getPendingKeys(), []);
  assert.equal(env.postCalls.length, 0);
  assert.equal(env.retryTimers.length, 0);

  // Case 2: Failed POST is superseded by a sibling window before retry runs -> nothing pending -> tutorial retry does not reschedule.
  env.setTutorialActive(false);
  env.S.focusModeEnabled = true;
  env.mod.saveSettings();
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.deepEqual(env.getPendingKeys(), ['focusModeEnabled']);
  assert.equal(env.retryTimers.length, 1);
  assert.equal(env.retryTimers[0].cleared, false);

  const sibWriteId = Date.now() + 1000;
  const sibPayload = JSON.stringify({
    proactiveVisionEnabled: true,
    focusModeEnabled: false,
    mergeMessagesEnabled: false,
    _sharedWriteMeta: {
      writerId: 'sibling-win',
      writeId: sibWriteId,
      changedKeys: ['focusModeEnabled'],
      hydrated: true,
      serverMerged: true,
      knownKeyWrites: { focusModeEnabled: { writeId: sibWriteId, writerId: 'sibling-win' } },
    },
  });
  env.storageListeners.forEach((fn) => fn({ key: 'project_neko_settings', newValue: sibPayload }));
  assert.deepEqual(env.getPendingKeys(), []);
  assert.equal(env.retryTimers[0].cleared, true);

  env.setTutorialActive(true);
  await env.mod.syncSettingsToServer({ isRetry: true });
  env.onlineListeners[0]();
  env.setTutorialActive(false);
  env.fireTutorialSuppressed({ active: false, reason: 'tutorial-ended' });
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 1, 'no retry timer may be scheduled once pending edits are cleared');

  // Case 3: Fresh user edit while tutorial is active (with no prior failed sync) does not arm a failed-sync retry timer during tutorial.
  env.setTutorialActive(true);
  env.S.mergeMessagesEnabled = true;
  env.mod.saveSettings();
  await env.flush();
  assert.deepEqual(env.getPendingKeys(), ['mergeMessagesEnabled']);
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 1, 'non-failed tutorial-suppressed edit must not arm a failed-sync retry timer');

  // Case 4: In-flight failing POST whose pending keys are superseded by a sibling before rejection must clear failed state cleanly.
  env.setTutorialActive(false);
  let rejectInFlightPost = null;
  env.setPostHandler(() => new Promise((_resolve, reject) => { rejectInFlightPost = reject; }));
  env.S.focusModeEnabled = true;
  const inflightSync = env.mod.syncSettingsToServer({ userInitiated: true });
  await env.flush();
  assert.equal(env.postCalls.length, 2);
  assert.equal(typeof rejectInFlightPost, 'function');

  const sibWriteId2 = Date.now() + 2000;
  const sibPayload2 = JSON.stringify({
    proactiveVisionEnabled: true,
    focusModeEnabled: false,
    mergeMessagesEnabled: false,
    _sharedWriteMeta: {
      writerId: 'sibling-win-2',
      writeId: sibWriteId2,
      changedKeys: ['focusModeEnabled', 'mergeMessagesEnabled'],
      hydrated: true,
      serverMerged: true,
      knownKeyWrites: {
        focusModeEnabled: { writeId: sibWriteId2, writerId: 'sibling-win-2' },
        mergeMessagesEnabled: { writeId: sibWriteId2, writerId: 'sibling-win-2' },
      },
    },
  });
  env.storageListeners.forEach((fn) => fn({ key: 'project_neko_settings', newValue: sibPayload2 }));
  assert.equal(env.S.focusModeEnabled, false);
  assert.equal(env.S.mergeMessagesEnabled, false);
  assert.deepEqual(env.getPendingKeys(), []);
  rejectInFlightPost(new Error('offline'));
  await inflightSync;
  assert.equal(env.retryTimers.length, 1, 'failing POST with no remaining pending keys must not arm a retry timer');

  // Confirm failed state did not leak into a subsequent tutorial-suppressed user edit (no retry timer during active tutorial),
  // AND that once tutorial ends, the genuine tutorial-deferred user edit flushes once and clears pending keys.
  env.setTutorialActive(true);
  env.S.focusModeEnabled = true;
  env.mod.saveSettings();
  await env.flush();
  assert.deepEqual(env.getPendingKeys(), ['focusModeEnabled']);
  assert.equal(env.retryTimers.length, 1, 'cleared failed state must not leak into subsequent tutorial-suppressed edits');

  env.setPostHandler((body) => Promise.resolve(makeResponse(true, 200, '"conversation-settings-3"', {
    success: true,
    revision: 3,
    settings: body,
    decisions: {},
  })));
  env.setTutorialActive(false);
  env.fireTutorialSuppressed({ active: false, reason: 'tutorial-ended' });
  await env.flush();
  assert.equal(env.postCalls.length, 3, 'tutorial end must flush a genuine user edit deferred during tutorial');
  assert.equal(env.postCalls[2].focusModeEnabled, true);
  assert.deepEqual(env.getPendingKeys(), []);
  assert.equal(env.retryTimers.length, 1);

  // Repeat tutorial-ended event once nothing is pending sends nothing.
  env.fireTutorialSuppressed({ active: false, reason: 'tutorial-ended' });
  await env.flush();
  assert.equal(env.postCalls.length, 3);
});

test('app-settings keeps tutorial-skipped retries strictly bounded and re-arms via online resume after tutorial ends', async () => {
  const env = createTutorialRetryEnv();
  await env.flush();

  // Initial failed edit arms retry #1 (4000ms).
  env.S.focusModeEnabled = true;
  env.mod.saveSettings();
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 1);
  assert.equal(env.retryTimers[0].ms, 4000);

  // Tutorial stays active across all 3 bounded backoff slots (4s -> 12s -> 30s -> stop).
  env.setTutorialActive(true);
  env.fireRetryTimer(env.retryTimers[0]);
  await env.flush();
  assert.equal(env.retryTimers.length, 2);
  assert.equal(env.retryTimers[1].ms, 12000);
  assert.equal(env.activeRetryTimers().length, 1);

  env.fireRetryTimer(env.retryTimers[1]);
  await env.flush();
  assert.equal(env.retryTimers.length, 3);
  assert.equal(env.retryTimers[2].ms, 30000);
  assert.equal(env.activeRetryTimers().length, 1);

  env.fireRetryTimer(env.retryTimers[2]);
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 3, 'tutorial-skipped retries must remain strictly bounded');
  assert.equal(env.activeRetryTimers().length, 0);

  // online event during tutorial resets attempt budget, skips POST, and arms fresh retry #1 (4000ms).
  env.onlineListeners[0]();
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 4);
  assert.equal(env.retryTimers[3].ms, 4000);
  assert.equal(env.activeRetryTimers().length, 1);

  // Tutorial ends and server recovers -> re-armed retry persists the pending edit!
  env.setTutorialActive(false);
  env.setPostHandler((body) => Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
    success: true,
    revision: 2,
    settings: body,
    decisions: {},
  })));
  env.fireRetryTimer(env.retryTimers[3]);
  await env.flush();
  assert.equal(env.postCalls.length, 2);
  assert.equal(env.postCalls[1].focusModeEnabled, true);
  assert.equal(env.retryTimers.length, 4);
  assert.equal(env.activeRetryTimers().length, 0);
});

test('app-settings flushes failed pending sync on neko:home-tutorial-features-suppressed active:false after all 3 backoff retries are exhausted', async () => {
  const env = createTutorialRetryEnv();
  await env.flush();

  assert.equal(env.tutorialSuppressedListeners.length, 1);

  // Initial failed edit arms retry #1 (4000ms).
  env.S.focusModeEnabled = true;
  env.mod.saveSettings();
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 1);
  assert.deepEqual(env.getPendingKeys(), ['focusModeEnabled']);

  // Tutorial runs longer than 46s and exhausts all 3 bounded backoff slots (4s -> 12s -> 30s).
  env.setTutorialActive(true);
  env.fireRetryTimer(env.retryTimers[0]);
  await env.flush();
  env.fireRetryTimer(env.retryTimers[1]);
  await env.flush();
  env.fireRetryTimer(env.retryTimers[2]);
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 3);
  assert.equal(env.activeRetryTimers().length, 0);

  // Backend is healthy again while tutorial is still active.
  env.setPostHandler((body) => Promise.resolve(makeResponse(true, 200, '"conversation-settings-2"', {
    success: true,
    revision: 2,
    settings: body,
    decisions: {},
  })));

  // active:true event and active:false from another layer while controller is still active are ignored.
  env.fireTutorialSuppressed({ active: true, reason: 'tutorial-enforced' });
  env.fireTutorialSuppressed({ active: false, source: 'avatar-reload' });
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 3);

  // Tutorial finishes and dispatches active:false WITHOUT online/visibilitychange/new edit -> immediately flushes!
  env.setTutorialActive(false);
  env.fireTutorialSuppressed({ active: false, reason: 'tutorial-ended' });
  await env.flush();
  assert.equal(env.postCalls.length, 2, 'tutorial suppression release must flush pending failed edit even after backoff exhaustion');
  assert.equal(env.postCalls[1].focusModeEnabled, true);
  assert.deepEqual(env.getPendingKeys(), []);
  assert.equal(env.retryTimers.length, 3);
  assert.equal(env.activeRetryTimers().length, 0);

  // Repeat active:false after confirmation sends nothing.
  env.fireTutorialSuppressed({ active: false, reason: 'tutorial-ended' });
  await env.flush();
  assert.equal(env.postCalls.length, 2);
});

test('app-settings clears failed sync state on successful POST even when _optimizationDecisionPendingSync stays pending', async () => {
  const env = createTutorialRetryEnv({
    initialSettings: {
      voiceInputResourceOptimizationEnabled: true,
      focusModeEnabled: false,
    },
  });
  await env.flush();

  // Initial optimization toggle fails POST -> marks _hasFailedServerSync and _optimizationDecisionPendingSync, arms retry #1 (4000ms).
  env.S.voiceInputResourceOptimizationEnabled = false;
  env.mod.saveSettings();
  await env.flush();
  assert.equal(env.postCalls.length, 1);
  assert.equal(env.retryTimers.length, 1);
  assert.equal(env.retryTimers[0].ms, 4000);

  // Retry #1 POST starts; while in flight, sibling window emits a newer unconfirmed optimizationDecision so
  // _lastOptimizationDecision no longer matches optimizationDecisionAtSend and _optimizationDecisionPendingSync stays true.
  let resolveRetryPost = null;
  env.setPostHandler((body) => new Promise((resolve) => {
    resolveRetryPost = () => resolve(makeResponse(true, 200, '"conversation-settings-2"', {
      success: true,
      revision: 2,
      settings: body,
      decisions: {},
    }));
  }));
  env.fireRetryTimer(env.retryTimers[0]);
  await env.flush();
  assert.equal(env.postCalls.length, 2);
  assert.equal(typeof resolveRetryPost, 'function');

  const sibWriteId = Date.now() + 5000;
  const sibPayload = JSON.stringify({
    voiceInputResourceOptimizationEnabled: true,
    focusModeEnabled: false,
    _sharedWriteMeta: {
      writerId: 'sibling-opt-win',
      writeId: sibWriteId,
      changedKeys: ['voiceInputResourceOptimizationEnabled'],
      hydrated: true,
      serverMerged: true,
      optimizationDecision: {
        writeId: sibWriteId,
        writerId: 'sibling-opt-win',
        value: true,
      },
      optimizationDecisionPendingSync: true,
      knownKeyWrites: {
        voiceInputResourceOptimizationEnabled: { writeId: sibWriteId, writerId: 'sibling-opt-win' },
      },
    },
  });
  env.storageListeners.forEach((fn) => fn({ key: 'project_neko_settings', newValue: sibPayload }));
  assert.equal(env.S.voiceInputResourceOptimizationEnabled, true);

  // In-flight retry POST succeeds (HTTP 200 success:true) -> must clear failed-sync retry state instead of arming redundant retries!
  resolveRetryPost();
  await env.flush();
  assert.equal(env.retryTimers.length, 1, 'successful POST must not arm redundant failed-sync retries');
  assert.equal(env.activeRetryTimers().length, 0);

  // Subsequent online / tutorial-ended events must not re-fire redundant POSTs either.
  env.onlineListeners[0]();
  env.fireTutorialSuppressed({ active: false, reason: 'tutorial-ended' });
  await env.flush();
  assert.equal(env.postCalls.length, 2);
});

test('app-settings keeps recovery active when an older retry POST succeeds while a newer local edit is queued and skipped by tutorial', async () => {
  // Sub-case A: recovery via armed backoff retry timer when tutorial exits without dispatching event.
  {
    const env = createTutorialRetryEnv();
    await env.flush();

    // Edit 1 fails POST -> arms retry #1 (4000ms).
    env.S.focusModeEnabled = true;
    env.mod.saveSettings();
    await env.flush();
    assert.equal(env.postCalls.length, 1);
    assert.equal(env.retryTimers.length, 1);

    // Retry #1 starts and stays in flight.
    let resolveOlderRetry = null;
    env.setPostHandler((body) => new Promise((resolve) => {
      resolveOlderRetry = () => resolve(makeResponse(true, 200, '"conversation-settings-2"', {
        success: true,
        revision: 2,
        settings: body,
        decisions: {},
      }));
    }));
    env.fireRetryTimer(env.retryTimers[0]);
    await env.flush();
    assert.equal(env.postCalls.length, 2);
    assert.equal(typeof resolveOlderRetry, 'function');

    // While older retry POST is in flight, user edits mergeMessagesEnabled=true AND tutorial activates.
    env.S.mergeMessagesEnabled = true;
    env.mod.saveSettings();
    env.setTutorialActive(true);

    // Older retry POST succeeds (acknowledging focusModeEnabled=true, leaving mergeMessagesEnabled pending).
    // Queued newer save then runs, sees tutorial active, and skips POST — MUST keep failed recovery armed!
    resolveOlderRetry();
    await env.flush();
    assert.equal(env.postCalls.length, 2);
    assert.deepEqual(env.getPendingKeys(), ['mergeMessagesEnabled']);
    assert.equal(env.retryTimers.length, 2, 'newer pending edit skipped by tutorial after older retry succeeded must arm recovery retry');
    assert.equal(env.retryTimers[1].ms, 4000);
    assert.equal(env.activeRetryTimers().length, 1);

    // Tutorial ends and armed retry fires -> newer edit persists to server!
    env.setTutorialActive(false);
    env.setPostHandler((body) => Promise.resolve(makeResponse(true, 200, '"conversation-settings-3"', {
      success: true,
      revision: 3,
      settings: body,
      decisions: {},
    })));
    env.fireRetryTimer(env.retryTimers[1]);
    await env.flush();
    assert.equal(env.postCalls.length, 3);
    assert.equal(env.postCalls[2].mergeMessagesEnabled, true);
    assert.deepEqual(env.getPendingKeys(), []);
    assert.equal(env.activeRetryTimers().length, 0);
  }

  // Sub-case B: same in-flight race, then tutorial ends via neko:home-tutorial-features-suppressed active:false -> immediate flush!
  {
    const env = createTutorialRetryEnv();
    await env.flush();

    env.S.focusModeEnabled = true;
    env.mod.saveSettings();
    await env.flush();

    let resolveOlderRetry = null;
    env.setPostHandler((body) => new Promise((resolve) => {
      resolveOlderRetry = () => resolve(makeResponse(true, 200, '"conversation-settings-2"', {
        success: true,
        revision: 2,
        settings: body,
        decisions: {},
      }));
    }));
    env.fireRetryTimer(env.retryTimers[0]);
    await env.flush();

    env.S.mergeMessagesEnabled = true;
    env.mod.saveSettings();
    env.setTutorialActive(true);
    resolveOlderRetry();
    await env.flush();
    assert.equal(env.postCalls.length, 2);
    assert.deepEqual(env.getPendingKeys(), ['mergeMessagesEnabled']);

    env.setTutorialActive(false);
    env.setPostHandler((body) => Promise.resolve(makeResponse(true, 200, '"conversation-settings-3"', {
      success: true,
      revision: 3,
      settings: body,
      decisions: {},
    })));
    env.fireTutorialSuppressed({ active: false, reason: 'tutorial-ended' });
    await env.flush();
    assert.equal(env.postCalls.length, 3, 'tutorial-ended event must flush newer edit skipped after older retry succeeded');
    assert.equal(env.postCalls[2].mergeMessagesEnabled, true);
    assert.deepEqual(env.getPendingKeys(), []);
    assert.equal(env.activeRetryTimers().length, 0);
  }
});
