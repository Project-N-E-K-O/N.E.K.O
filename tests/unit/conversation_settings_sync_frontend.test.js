'use strict';

const { readWebSocketSource, handlerBody } = require('../support/websocket-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const { foundationScript } = require('../frontend/foundation-source.cjs');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const APP_SETTINGS_PATH = path.join(ROOT, 'static', 'app', 'app-settings.js');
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  const wsSource = readWebSocketSource();
  assert.match(wsSource, /let _lastAppliedUiLanguageRevision = null;/);
  assert.match(wsSource, /let _lastAppliedUiLanguageFallbackRevision = null;/);

  // Settings and display resources must bypass stream suppression on every window.
  for (const name of ['chat_avatar_changed', 'user_avatar_changed', 'conversation_settings_changed', 'task_outcome_stage', 'task_outcome_commit']) {
    assert.doesNotMatch(handlerBody(wsSource, name), /S\.suppressAssistantStreamUntilNextSession/);
  }
  const block = handlerBody(wsSource, 'conversation_settings_changed');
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

function createI18nEnv({ isEditorPage = false, changeImpl, initImpl, observeTimer, serverPreferences = {}, configureWindow } = {}) {
  const store = new Map();
  const listeners = new Map();
  const i18nEvents = new Map();
  const startedLoads = [];
  const committedLoads = [];
  const events = [];

  const mockI18next = {
    language: 'zh-CN',
    isInitialized: true,
    use() { return this; },
    init(options, cb) {
      this.language = options.lng;
      if (initImpl) initImpl(options, cb);
      else cb(null, (k) => k);
    },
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
    CustomEvent: class extends Event {
      constructor(type, options = {}) { super(type, options); this.detail = options.detail; }
    },
    AbortSignal,
    URLSearchParams,
    HTMLImageElement: class {},
    MutationObserver: class { observe() {} disconnect() {} },
    setTimeout(fn, ms) {
      observeTimer?.(fn, ms);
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
    fetch: () => Promise.resolve({ ok: true, json: async () => serverPreferences }),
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
    removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
    dispatchEvent(event) {
      events.push(event);
      for (const handler of (listeners.get(event.type) || [])) handler(event);
      return !event.defaultPrevented;
    },
  };
  configureWindow?.(sandbox.window, sandbox.CustomEvent);
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(I18N_PATH, 'utf8'), sandbox);
  const dispatchLanguage = (detail, cancelable = true) => sandbox.window.dispatchEvent(
    new sandbox.CustomEvent('neko:interface-language', { detail, cancelable }),
  );
  const send = (language, characterName) => dispatchLanguage(JSON.stringify({ language, characterName }));
  return { sandbox, mockI18next, store, listeners, startedLoads, committedLoads, events, dispatchLanguage, send };
}

const flushI18n = () => new Promise(resolve => setImmediate(resolve));

function languagePage({ opener = null, bridge = false, url = '/chat', ...options } = {}) {
  return createI18nEnv({
    ...options,
    configureWindow(win, CustomEvent) {
      win.location = new URL(url, 'https://desktop.invalid');
      win.CustomEvent = CustomEvent;
      win.top = win;
      win.opener = opener;
      if (bridge) win.addEventListener('neko:has-interface-language-bridge', event => event.preventDefault());
    },
  });
}

test('a desktop opener relays only the newest interface language to its unbridged game', async () => {
  let finish;
  const chat = languagePage({ bridge: true, url: '/chat_full' });
  const game = languagePage({
    opener: chat.sandbox.window, url: '/watch_together',
    initImpl(_opts, done) { finish = () => done(null); },
    serverPreferences: { uiLanguage: 'en' },
  });
  await flushI18n();
  assert.equal(chat.send('ja', 'Parent only'), false);
  assert.equal(chat.send('zh-TW', 'Parent only'), false);
  assert.equal(chat.send('zh-TW', 'Parent only'), false);
  assert.deepEqual(game.startedLoads, []);
  finish();
  await flushI18n();
  assert.deepEqual(game.committedLoads, ['zh-TW']);
  assert.equal(game.sandbox.window.getExplicitConversationLanguagePreference('Parent only'), '');
  assert.deepEqual(chat.events.filter(e => e.type === 'neko:opener-interface-language').map(e => e.detail),
    ['ja', 'zh-TW', 'zh-TW']);
  assert.equal(game.events.some(e => e.type === 'neko:opener-interface-language'), false);

  chat.send('zh-TW');
  chat.send('es');
  chat.send('es');
  await flushI18n();
  assert.deepEqual(game.committedLoads, ['zh-TW', 'es']);
  await chat.sandbox.window.changeLanguage('ko');
  assert.deepEqual(game.committedLoads, ['zh-TW', 'es'], 'local language edits never relay');
});

test('ordinary web, cross-origin, feed and directly bridged children never subscribe to the opener', async () => {
  const owner = languagePage({ bridge: true });
  const browser = languagePage();
  const feed = languagePage({ bridge: true, url: '/feed/friends' });
  const pages = [
    languagePage({ opener: browser.sandbox.window }),
    languagePage({ opener: owner.sandbox.window, url: 'https://other.invalid/game' }),
    languagePage({ opener: owner.sandbox.window, url: '/feed' }),
    languagePage({ opener: feed.sandbox.window }),
    languagePage({ opener: owner.sandbox.window, bridge: true }),
    languagePage({ opener: { get top() { throw new Error('cross-origin'); } } }),
  ];
  await flushI18n();
  for (const env of [owner, browser, feed]) assert.equal(env.listeners.has('neko:opener-interface-language'), false);
  owner.send('pt');
  browser.send('pt');
  assert.equal(feed.send('pt'), true);
  await flushI18n();
  for (const page of pages) assert.deepEqual(page.startedLoads, []);
});

test('the game detaches on pagehide, rebinds once and rejects a changed opener or invalid detail', async () => {
  const owner = languagePage({ bridge: true });
  const win = owner.sandbox.window;
  const game = languagePage({ opener: win, url: '/soccer_demo' });
  await flushI18n();
  const listeners = owner.listeners.get('neko:opener-interface-language');
  assert.equal(listeners.size, 1);
  game.sandbox.window.dispatchEvent(new Event('pagehide'));
  assert.equal(listeners.size, 0);
  owner.send('ru');
  game.sandbox.window.dispatchEvent(new Event('pageshow'));
  game.sandbox.window.dispatchEvent(new Event('pageshow'));
  assert.equal(listeners.size, 1);
  for (const detail of ['unsupported', { language: 'pt', characterName: 'Other' }]) {
    win.dispatchEvent(new win.CustomEvent('neko:opener-interface-language', { detail }));
  }
  owner.send('ko');
  await flushI18n();
  assert.deepEqual(game.committedLoads, ['ko']);
  win.location = new URL('https://other.invalid/');
  owner.send('ja');
  await flushI18n();
  assert.deepEqual(game.committedLoads, ['ko']);
});

test('desktop interface events acknowledge only supported JSON and update just the named conversation', async () => {
  const env = createI18nEnv();
  const win = env.sandbox.window;
  win.lanlan_config = { lanlan_name: 'Current' };
  env.store.set('userLanguage', 'en');
  env.store.set('subtitleEnabled', 'true');
  await flushI18n();
  for (const detail of [
    null, { language: 'ko' }, '{', 'null', '[]', '{}',
    '{"language":"en-US"}', '{"language":"ja","characterName":7}',
    '{"language":"ja","handler":"other"}', '{"language":"xx"}',
  ]) {
    assert.equal(env.dispatchLanguage(detail), true);
  }
  assert.equal(env.dispatchLanguage('{"language":"ja"}', false), true);
  assert.deepEqual(env.startedLoads, []);
  assert.equal(env.store.has('i18nextLng'), false);

  const name = 'Other / 猫';
  assert.equal(env.send('ja', name), false, 'synchronous acknowledgement suppresses preload fallback');
  assert.equal(win.getExplicitConversationLanguagePreference(name), 'ja');
  const changed = env.events.filter(event => event.type === 'neko:conversation-language-changed');
  assert.equal(changed.length, 1);
  assert.equal(changed[0].detail.character_name, name);
  assert.equal(changed[0].detail.source, 'interface-language');
  await flushI18n();
  assert.deepEqual(env.committedLoads, ['ja']);
  assert.equal(env.sandbox.document.documentElement.lang, 'ja');
  for (const language of ['zh-CN', 'zh-TW', 'en', 'ko', 'ru', 'es', 'pt']) {
    assert.equal(env.send(language, null), false);
    await flushI18n();
  }
  assert.equal(win.getExplicitConversationLanguagePreference('Current'), '');
  assert.equal(win.getExplicitConversationLanguagePreference(name), 'ja');
  assert.equal(env.store.get('i18nextLng'), 'pt');
  assert.equal(env.store.get('userLanguage'), 'en');
  assert.equal(env.store.get('subtitleEnabled'), 'true');
});

test('a selection during startup supersedes old server preferences and waits for resources once', async () => {
  let finish;
  const env = createI18nEnv({
    serverPreferences: { uiLanguage: 'ja' },
    initImpl(options, cb) { finish = () => cb(null); },
  });
  assert.equal(env.send('en', 'First'), false);
  assert.equal(env.send('ko', 'Second'), false);
  await flushI18n();
  assert.equal(env.mockI18next.language, 'ko');
  assert.equal(env.send('es'), false);
  assert.equal(env.send('pt'), false);
  assert.deepEqual(env.startedLoads, []);
  assert.equal(env.events.some(event => event.type === 'localechange'), false);
  finish();
  await flushI18n();
  assert.deepEqual(env.committedLoads, ['pt']);
  assert.equal(env.store.get('i18nextLng'), 'pt');
  assert.equal(env.store.get('nekoConversationLanguage:First'), 'en');
  assert.equal(env.store.get('nekoConversationLanguage:Second'), 'ko');
  assert.equal(env.events.filter(event => event.type === 'localechange').length, 1);
});

test('desktop and manual language requests share one queue, including rejection and manual supersession', async () => {
  let release;
  const env = createI18nEnv({ changeImpl: async (language) => {
    if (language === 'ja') {
      await new Promise(resolve => { release = resolve; });
      throw new Error('resource load failed');
    }
  } });
  await flushI18n();
  const win = env.sandbox.window;
  assert.equal(env.send('ja'), false);
  assert.equal(env.send('ko'), false);
  const manual = win.changeLanguage('es');
  assert.deepEqual(env.startedLoads, ['ja']);
  release();
  await manual;
  assert.deepEqual(env.startedLoads, ['ja', 'es']);
  assert.deepEqual(env.committedLoads, ['es']);
  assert.equal(env.store.get('i18nextLng'), 'es');
  env.sandbox.localStorage.setItem = () => { throw new Error('storage disabled'); };
  assert.equal(env.send('ru', 'Other'), false);
  await flushI18n();
  assert.equal(win.getExplicitConversationLanguagePreference('Other'), 'ru');
  assert.equal(env.sandbox.document.documentElement.lang, 'ru');
});

test('a slow language swap cannot suppress the normal startup deadline or discard the working bundle', async () => {
  let finish, release, deadline;
  const env = createI18nEnv({
    initImpl(options, cb) { finish = () => cb(null); },
    observeTimer(fn, ms) { if (ms === 30000) deadline = fn; },
    changeImpl: () => new Promise(resolve => { release = resolve; }),
  });
  await flushI18n();
  assert.equal(env.send('ja'), false);
  finish();
  assert.equal(env.events.filter(event => event.type === 'localechange').length, 0);
  deadline();
  assert.equal(env.events.filter(event => event.type === 'localechange').length, 1);
  assert.equal(env.sandbox.window.i18n, env.mockI18next);
  release();
  await flushI18n();
  assert.equal(env.mockI18next.language, 'ja');
  assert.equal(env.events.filter(event => event.type === 'localechange').length, 2);
});

test('desktop updates remain observable after failed initialization and rejected startup changes', async () => {
  const fallback = createI18nEnv({ initImpl(options, cb) { cb(new Error('unavailable')); } });
  await flushI18n();
  assert.equal(fallback.send('zh-TW'), false);
  assert.equal(fallback.sandbox.window.i18n.language, 'zh-TW');
  assert.equal(fallback.events.at(-1).type, 'localechange');
  assert.equal(fallback.events.at(-1).detail.source, 'interface-language');
  assert.deepEqual(fallback.startedLoads, []);

  let finish;
  const pending = createI18nEnv({
    initImpl(options, cb) { finish = () => cb(null); },
    changeImpl: async () => { throw new Error('resource load failed'); },
  });
  await flushI18n();
  assert.equal(pending.send('ru'), false);
  finish();
  await flushI18n();
  assert.equal(pending.events.filter(event => event.type === 'localechange').length, 1);
  assert.deepEqual(pending.committedLoads, []);
});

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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);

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
    vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
    vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
    vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);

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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);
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
  vm.runInContext(flatDomainScript(APP_SETTINGS_PATH), sandbox);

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

test('1B-B1c CrossWindowBus syncs conversation settings across isolated /chat_full partition, mirrors localStorage without echo, and deduplicates same-partition dual transports', async () => {
  const busSrc = foundationScript('cross-window-bus');
  const storeSrc = flatDomainScript('static/app/app-settings-store.js');
  const stateSrc = foundationScript('app-state');
  const settingsSrc = flatDomainScript(APP_SETTINGS_PATH);

  const peers = new Map();
  const busPublishes = [];
  let seq = 0;

  function bootWindow(id, role, pathname) {
    const storage = new Map();
    const storageWrites = [];
    const listeners = new Map();
    const subscribers = new Set();
    const changedEvents = [];
    const hostBus = {
      publish(topic, payload, opts) {
        seq += 1;
        const env = {
          protocolVersion: 1,
          msgId: seq,
          topic,
          targetScope: (opts && opts.targetScope) || 'others',
          senderRole: role,
          senderId: id,
          origin: 'http://127.0.0.1:48911',
          timestamp: Date.now(),
          payload: JSON.parse(JSON.stringify(payload)),
        };
        busPublishes.push(env);
        for (const [peerId, peer] of peers.entries()) {
          if (peerId === id) continue;
          for (const sub of [...peer.subscribers]) {
            if (sub.topic && sub.topic !== topic) continue;
            sub.fn(JSON.parse(JSON.stringify(env)));
          }
        }
        return Promise.resolve({ ok: true, msgId: seq });
      },
      subscribe(topicOrFn, maybeFn) {
        const entry = typeof topicOrFn === 'function'
          ? { topic: null, fn: topicOrFn }
          : { topic: topicOrFn, fn: maybeFn };
        subscribers.add(entry);
        return () => subscribers.delete(entry);
      },
    };
    const sandbox = {
      console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
      navigator: { userAgent: 'node', language: 'zh-CN' },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
      AbortController,
      setInterval() { return 0; },
      clearInterval() {},
      setTimeout(fn, ms) {
        const t = setTimeout(fn, ms);
        if (t && typeof t.unref === 'function') t.unref();
        return t;
      },
      clearTimeout,
      document: { readyState: 'complete', getElementById() { return null; }, addEventListener() {} },
      localStorage: {
        getItem(k) { return storage.has(k) ? storage.get(k) : null; },
        setItem(k, v) { storageWrites.push({ key: k, value: String(v) }); storage.set(k, String(v)); },
        removeItem(k) { storage.delete(k); },
      },
      fetch(url, opts) {
        if (opts && opts.method === 'POST') {
          const body = JSON.parse(opts.body);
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
          settings: { proactiveChatEnabled: true, focusModeEnabled: false, mergeMessagesEnabled: false },
          decisions: {},
        }));
      },
    };
    sandbox.window = {
      location: { pathname, origin: 'http://127.0.0.1:48911' },
      nekoDesktopHost: { bus: hostBus },
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener() {},
      dispatchEvent(ev) {
        if (ev && ev.type === 'neko:settings-changed') {
          changedEvents.push(JSON.parse(JSON.stringify(ev.detail || {})));
        }
        (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
        return true;
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
    vm.runInContext(storeSrc, sandbox, { filename: 'app-settings-store.js' });
    vm.runInContext(stateSrc, sandbox, { filename: 'app-state.js' });
    vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });
    const peer = {
      win: sandbox.window,
      S: sandbox.window.appState,
      store: sandbox.window.NekoSettingsStore,
      mod: sandbox.window.appSettings,
      storage,
      storageWrites,
      subscribers,
      changedEvents,
      fireStorage(key, newValue) {
        sandbox.window.dispatchEvent({ type: 'storage', key, newValue });
      },
    };
    peers.set(id, peer);
    return peer;
  }

  const pet = bootWindow(1, 'pet', '/');
  const chatFull = bootWindow(2, 'full-chat', '/chat_full');
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  // Pet mutates proactiveChatEnabled & focusModeEnabled and saves -> isolated /chat_full receives via CrossWindowBus!
  const pubBefore = busPublishes.length;
  chatFull.changedEvents.length = 0;
  pet.S.proactiveChatEnabled = false;
  pet.S.focusModeEnabled = true;
  pet.mod.saveSettings({ skipServerSync: true });

  assert.equal(chatFull.S.proactiveChatEnabled, false, 'isolated /chat_full must receive proactiveChatEnabled via CrossWindowBus');
  assert.equal(chatFull.S.focusModeEnabled, true, 'isolated /chat_full must receive focusModeEnabled via CrossWindowBus');
  assert.equal(chatFull.store.get('proactiveChatEnabled'), false);
  assert.equal(chatFull.store.get('allowInterrupt'), false);
  assert.ok(
    chatFull.changedEvents.some((e) => e.key === 'proactiveChatEnabled' && e.value === false && e.external === true),
    'receiver must emit NekoSettingsStore external change notification',
  );
  const mirroredRaw = chatFull.storage.get('project_neko_settings');
  assert.ok(mirroredRaw, 'isolated /chat_full must mirror accepted bus settings into its localStorage');
  const mirrored = JSON.parse(mirroredRaw);
  assert.equal(mirrored.proactiveChatEnabled, false);
  assert.equal(mirrored.focusModeEnabled, true);
  assert.equal(busPublishes.length, pubBefore + 1, 'isolated receiver must NOT echo conversation-snapshot back over CrossWindowBus');

  // Same-partition dual-transport dedup: pet's written raw snapshot delivered via storage event AFTER bus already delivered it.
  const petRaw = pet.storage.get('project_neko_settings');
  assert.ok(petRaw);
  const chatFullChangesBeforeDup = chatFull.changedEvents.length;
  const writesBeforeDup = chatFull.storageWrites.length;
  chatFull.fireStorage('project_neko_settings', petRaw);
  assert.equal(chatFull.changedEvents.length, chatFullChangesBeforeDup, 'duplicate storage event after bus delivery must be deduplicated');
  assert.equal(chatFull.storageWrites.length, writesBeforeDup);

  // Reverse order dedup: storage arrives BEFORE bus for a new writeId -> bus delivery is deduplicated.
  const synthetic = JSON.parse(petRaw);
  synthetic.mergeMessagesEnabled = true;
  synthetic._sharedWriteMeta.writeId += 100;
  synthetic._sharedWriteMeta.changedKeys = ['mergeMessagesEnabled'];
  synthetic._sharedWriteMeta.knownKeyWrites = Object.assign({}, synthetic._sharedWriteMeta.knownKeyWrites, {
    mergeMessagesEnabled: { writeId: synthetic._sharedWriteMeta.writeId, writerId: synthetic._sharedWriteMeta.writerId },
  });
  const syntheticRaw = JSON.stringify(synthetic);
  chatFull.changedEvents.length = 0;
  chatFull.fireStorage('project_neko_settings', syntheticRaw);
  assert.equal(chatFull.S.mergeMessagesEnabled, true);
  const changesAfterStorage = chatFull.changedEvents.length;
  assert.ok(changesAfterStorage >= 1);
  // Now deliver the exact same snapshot over CrossWindowBus -> must be ignored as duplicate.
  for (const sub of [...chatFull.subscribers]) {
    sub.fn({
      protocolVersion: 1,
      msgId: 999,
      topic: 'settings-sync',
      targetScope: 'others',
      senderRole: 'pet',
      senderId: 1,
      origin: 'http://127.0.0.1:48911',
      timestamp: Date.now(),
      payload: { kind: 'conversation-snapshot', snapshot: synthetic },
    });
  }
  assert.equal(chatFull.changedEvents.length, changesAfterStorage, 'duplicate bus delivery after storage event must be deduplicated');
});

test('1B-B1c C9 deferred reconciliation in app-settings.js replays remote updates gated by store.isPending once pending settles', async () => {
  const settingsSrc = flatDomainScript(APP_SETTINGS_PATH);

  function createPendingEnv() {
    const storage = new Map();
    const listeners = new Map();
    const pendingKeys = new Set();
    const storeSubscribers = new Set();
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
      document: { getElementById() { return null; }, addEventListener() {} },
      localStorage: {
        getItem(k) { return storage.has(k) ? storage.get(k) : null; },
        setItem(k, v) { storage.set(k, String(v)); },
        removeItem(k) { storage.delete(k); },
      },
      fetch() {
        return Promise.resolve(makeResponse(true, 200, '"conversation-settings-1"', {
          success: true,
          revision: 1,
          settings: { proactiveVisionEnabled: true, focusModeEnabled: false },
          decisions: {},
        }));
      },
    };
    sandbox.window = {
      appState: {
        proactiveVisionEnabled: true,
        focusModeEnabled: false,
        settingsHydrated: false,
      },
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      NekoSettingsStore: {
        isPending(k) { return pendingKeys.has(k); },
        subscribe(fn) { storeSubscribers.add(fn); return () => storeSubscribers.delete(fn); },
        notifyExternalChange() {},
        markHydrated() {},
        bindPersistenceBridge() {},
        markExplicitDirty() {},
      },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener() {},
      dispatchEvent(ev) {
        (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
        return true;
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });
    return {
      win: sandbox.window,
      S: sandbox.window.appState,
      mod: sandbox.window.appSettings,
      storage,
      pendingKeys,
      settleKey(key, value, ok) {
        pendingKeys.delete(key);
        for (const fn of [...storeSubscribers]) {
          fn({ key, value, ok });
        }
      },
      deliverStorage(payload) {
        sandbox.window.dispatchEvent({
          type: 'storage',
          key: 'project_neko_settings',
          newValue: JSON.stringify(payload),
        });
      },
    };
  }

  // Case 1: Remote turns proactiveVisionEnabled=false while local store has proactiveVisionEnabled pending (optimistic true).
  // While pending, S stays true; once local pending settles (failed), deferred replay adopts remote false!
  {
    const env = createPendingEnv();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    env.pendingKeys.add('proactiveVisionEnabled');
    env.deliverStorage({
      proactiveVisionEnabled: false,
      _sharedWriteMeta: {
        writerId: 'peer-win-A',
        writeId: Date.now() + 5000,
        changedKeys: ['proactiveVisionEnabled'],
        knownKeyWrites: {
          proactiveVisionEnabled: { writeId: Date.now() + 5000, writerId: 'peer-win-A' },
        },
        hydrated: true,
        serverMerged: true,
      },
    });
    assert.equal(env.S.proactiveVisionEnabled, true, 'must hold remote update while store key is pending');
    env.settleKey('proactiveVisionEnabled', true, false);
    assert.equal(env.S.proactiveVisionEnabled, false, 'C9: deferred remote update must reconcile after pending settles');
  }

  // Case 2: Alias pending (privacyMode maps to proactiveVisionEnabled):
  // (a) acceptable remote snapshot MUST be deferred while ONLY privacyMode is pending,
  //     and settling privacyMode adopts it when no newer local write intervened;
  // (b) if a newer local write arrives before privacyMode settles, deferred replay MUST enforce
  //     provenance and preserve the newer local write!
  {
    // (a) Positive alias-deferral control: acceptable remote writeId > localWriteId is held while
    // ONLY privacyMode is pending, then adopted when privacyMode settles.
    const envHold = createPendingEnv();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    envHold.S.proactiveVisionEnabled = false;
    envHold.mod.saveSettings({ skipServerSync: true, explicitSharedKeys: ['proactiveVisionEnabled'] });
    const baseSaved = JSON.parse(envHold.storage.get('project_neko_settings'));
    const baseWriteId = baseSaved._sharedWriteMeta.writeId;

    envHold.pendingKeys.add('privacyMode');
    envHold.deliverStorage({
      proactiveVisionEnabled: true,
      _sharedWriteMeta: {
        writerId: 'peer-win-B-hold',
        writeId: baseWriteId + 10,
        changedKeys: ['proactiveVisionEnabled'],
        knownKeyWrites: {
          proactiveVisionEnabled: { writeId: baseWriteId + 10, writerId: 'peer-win-B-hold' },
        },
        hydrated: true,
        serverMerged: true,
      },
    });
    assert.equal(envHold.S.proactiveVisionEnabled, false, 'C9: acceptable remote update must be held while ONLY privacyMode alias is pending');
    envHold.settleKey('privacyMode', true, true);
    assert.equal(envHold.S.proactiveVisionEnabled, true, 'C9: settling privacyMode alias must replay held remote update when no newer local write occurred');

    // (b) Provenance guard on deferred replay: acceptable remote update enters pending queue via
    // privacyMode alias, then a newer local write occurs BEFORE settle -> replay must NOT clobber it!
    const env = createPendingEnv();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    env.S.proactiveVisionEnabled = false;
    env.mod.saveSettings({ skipServerSync: true, explicitSharedKeys: ['proactiveVisionEnabled'] });
    const localSaved1 = JSON.parse(env.storage.get('project_neko_settings'));
    const localWriteId1 = localSaved1._sharedWriteMeta.writeId;

    env.pendingKeys.add('privacyMode');
    const acceptableRemoteWriteId = localWriteId1 + 10;
    env.deliverStorage({
      proactiveVisionEnabled: true,
      _sharedWriteMeta: {
        writerId: 'peer-win-B',
        writeId: acceptableRemoteWriteId,
        changedKeys: ['proactiveVisionEnabled'],
        knownKeyWrites: {
          proactiveVisionEnabled: { writeId: acceptableRemoteWriteId, writerId: 'peer-win-B' },
        },
        hydrated: true,
        serverMerged: true,
      },
    });
    assert.equal(env.S.proactiveVisionEnabled, false, 'C9: acceptable remote update must wait on privacyMode alias instead of applying immediately');

    // Before privacyMode settles, a newer local write (writeId > acceptableRemoteWriteId) commits false.
    env.S.proactiveVisionEnabled = false;
    env.mod.saveSettings({ skipServerSync: true, explicitSharedKeys: ['proactiveVisionEnabled'] });
    const localSaved2 = JSON.parse(env.storage.get('project_neko_settings'));
    assert.ok(localSaved2._sharedWriteMeta.writeId > acceptableRemoteWriteId, 'newer local write must outrank deferred remote writeId');

    env.settleKey('privacyMode', true, true);
    assert.equal(env.S.proactiveVisionEnabled, false, 'C9: deferred replay must still enforce provenance and preserve newer local write');
  }
});

test('1B-B1c #706 #1: pending ASR/optimization/providerPreference holds side effects until adoption and replays cleanly after unrelated higher writeId', async () => {
  const settingsSrc = flatDomainScript(APP_SETTINGS_PATH);
  const storage = new Map();
  const listeners = new Map();
  const pendingKeys = new Set();
  const storeSubscribers = new Set();
  const voicePendingEvents = [];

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
    document: { getElementById() { return null; }, addEventListener() {} },
    localStorage: {
      getItem(k) { return storage.has(k) ? storage.get(k) : null; },
      setItem(k, v) { storage.set(k, String(v)); },
      removeItem(k) { storage.delete(k); },
    },
    fetch() {
      // Keep boot GET unresolved so S.settingsHydrated stays false unless leaked.
      return new Promise(() => {});
    },
  };
  sandbox.window = {
    appState: {
      proactiveChatEnabled: true,
      independentAsrEnabled: false,
      voiceInputResourceOptimizationEnabled: false,
      independentAsrProviderPreference: 'auto',
      settingsHydrated: false,
      independentAsrAuthoritative: false,
      voiceSessionStartEpoch: 1,
      voiceSettingsPendingUntilEpoch: 0,
      pendingVoiceRouteIndependentAsr: null,
    },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    NekoSettingsStore: {
      isPending(k) { return pendingKeys.has(k); },
      subscribe(fn) { storeSubscribers.add(fn); return () => storeSubscribers.delete(fn); },
      notifyExternalChange() {},
      markHydrated() {},
      bindPersistenceBridge() {},
      markExplicitDirty() {},
    },
    scheduleProactiveChat() {},
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener() {},
    dispatchEvent(ev) {
      if (ev.type === 'neko:voice-settings-pending-changed') {
        voicePendingEvents.push(ev);
      }
      (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
      return true;
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });

  const S = sandbox.window.appState;
  const now = Date.now();
  pendingKeys.add('independentAsrEnabled');
  pendingKeys.add('voiceInputResourceOptimizationEnabled');
  pendingKeys.add('independentAsrProviderPreference');

  // Incoming explicit voice-setting flips while all 3 keys are pending in store.
  sandbox.window.dispatchEvent({
    type: 'storage',
    key: 'project_neko_settings',
    newValue: JSON.stringify({
      independentAsrEnabled: true,
      voiceInputResourceOptimizationEnabled: true,
      independentAsrProviderPreference: 'faster_whisper',
      _sharedWriteMeta: {
        writerId: 'peer-voice',
        writeId: now + 1000,
        changedKeys: [
          'independentAsrEnabled',
          'voiceInputResourceOptimizationEnabled',
          'independentAsrProviderPreference',
        ],
        knownKeyWrites: {
          voiceInputResourceOptimizationEnabled: { writeId: now + 1000, writerId: 'peer-voice' },
          independentAsrProviderPreference: { writeId: now + 1000, writerId: 'peer-voice' },
        },
        asrDecision: { writeId: now + 1000, writerId: 'peer-voice', value: true },
        optimizationDecision: { writeId: now + 1000, writerId: 'peer-voice', value: true },
        hydrated: true,
        serverMerged: true,
        asrAuthoritative: true,
      },
    }),
  });

  // Must NOT leak any side effects while pending!
  assert.equal(S.independentAsrEnabled, false);
  assert.equal(S.voiceInputResourceOptimizationEnabled, false);
  assert.equal(S.independentAsrProviderPreference, 'auto');
  assert.equal(S.settingsHydrated, false, 'pending voice keys must not leak S.settingsHydrated');
  assert.equal(S.independentAsrAuthoritative, false, 'pending ASR key must not leak S.independentAsrAuthoritative');
  assert.equal(voicePendingEvents.length, 0, 'pending voice keys must not dispatch neko:voice-settings-pending-changed before adoption');

  // Unrelated snapshot arrives with MUCH higher writeId, advancing _lastAppliedSharedWriteId past now+1000!
  sandbox.window.dispatchEvent({
    type: 'storage',
    key: 'project_neko_settings',
    newValue: JSON.stringify({
      proactiveChatEnabled: false,
      _sharedWriteMeta: {
        writerId: 'peer-other',
        writeId: now + 5000,
        changedKeys: ['proactiveChatEnabled'],
        knownKeyWrites: {
          proactiveChatEnabled: { writeId: now + 5000, writerId: 'peer-other' },
        },
        hydrated: true,
        serverMerged: true,
      },
    }),
  });
  assert.equal(S.proactiveChatEnabled, false);
  assert.equal(voicePendingEvents.length, 0);

  // Settle all 3 local writes with ok:false -> deferred replay MUST NOT self-lock and MUST adopt all 3 flips + emit side effects!
  for (const key of ['independentAsrEnabled', 'voiceInputResourceOptimizationEnabled', 'independentAsrProviderPreference']) {
    pendingKeys.delete(key);
    for (const fn of [...storeSubscribers]) {
      fn({ key, value: S[key], ok: false });
    }
  }
  assert.equal(S.independentAsrEnabled, true, 'deferred replay must adopt independentAsrEnabled despite unrelated higher writeId');
  assert.equal(S.voiceInputResourceOptimizationEnabled, true, 'deferred replay must adopt voiceInputResourceOptimizationEnabled');
  assert.equal(S.independentAsrProviderPreference, 'faster_whisper', 'deferred replay must adopt independentAsrProviderPreference');
  assert.equal(S.settingsHydrated, true, 'adopted deferred replay must mark S.settingsHydrated');
  assert.equal(S.independentAsrAuthoritative, true, 'adopted deferred ASR replay must grant authority');
  assert.ok(voicePendingEvents.length >= 1, 'adopted deferred voice replay must emit neko:voice-settings-pending-changed');
});

test('1B-B1c #706 #2: _deferPendingSharedSnapshot preserves higher-priority provenance and drops metadata-less legacy snapshot on ok:true settle', async () => {
  const settingsSrc = flatDomainScript(APP_SETTINGS_PATH);
  function makeEnv() {
    const storage = new Map();
    const listeners = new Map();
    const pendingKeys = new Set();
    const storeSubscribers = new Set();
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
      document: { getElementById() { return null; }, addEventListener() {} },
      localStorage: {
        getItem(k) { return storage.has(k) ? storage.get(k) : null; },
        setItem(k, v) { storage.set(k, String(v)); },
        removeItem(k) { storage.delete(k); },
      },
      fetch() {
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
      NekoSettingsStore: {
        isPending(k) { return pendingKeys.has(k); },
        subscribe(fn) { storeSubscribers.add(fn); return () => storeSubscribers.delete(fn); },
        notifyExternalChange() {},
        markHydrated() {},
        bindPersistenceBridge() {},
        markExplicitDirty() {},
      },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener() {},
      dispatchEvent(ev) {
        (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
        return true;
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });
    return {
      S: sandbox.window.appState,
      pendingKeys,
      settleKey(key, value, ok) {
        pendingKeys.delete(key);
        for (const fn of [...storeSubscribers]) fn({ key, value, ok });
      },
      deliver(payload) {
        sandbox.window.dispatchEvent({
          type: 'storage',
          key: 'project_neko_settings',
          newValue: JSON.stringify(payload),
        });
      },
    };
  }

  // (a) Higher per-key provenance (explicit T+5000) must NOT be clobbered by unrelated newer envelope (T+9000) carrying stale key token (T+1000).
  {
    const env = makeEnv();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    const now = Date.now();
    env.pendingKeys.add('proactiveVisionEnabled');
    env.deliver({
      proactiveVisionEnabled: false,
      _sharedWriteMeta: {
        writerId: 'peer-explicit',
        writeId: now + 5000,
        changedKeys: ['proactiveVisionEnabled'],
        knownKeyWrites: { proactiveVisionEnabled: { writeId: now + 5000, writerId: 'peer-explicit' } },
        hydrated: true,
        serverMerged: true,
      },
    });
    env.deliver({
      proactiveVisionEnabled: true,
      focusModeEnabled: true,
      _sharedWriteMeta: {
        writerId: 'peer-stale-copy',
        writeId: now + 9000,
        changedKeys: ['focusModeEnabled'],
        knownKeyWrites: {
          focusModeEnabled: { writeId: now + 9000, writerId: 'peer-stale-copy' },
          proactiveVisionEnabled: { writeId: now + 1000, writerId: 'peer-old' },
        },
        hydrated: true,
        serverMerged: true,
      },
    });
    env.settleKey('proactiveVisionEnabled', true, false);
    assert.equal(env.S.proactiveVisionEnabled, false, 'queued higher-priority provenance must not be clobbered by stale per-key copy');
  }

  // (b) Legacy metadata-less snapshot queued while pending is dropped on ok:true settle and applied on ok:false settle.
  {
    const env = makeEnv();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    env.pendingKeys.add('focusModeEnabled');
    env.deliver({ focusModeEnabled: true }); // legacy: no _sharedWriteMeta
    env.settleKey('focusModeEnabled', false, true);
    assert.equal(env.S.focusModeEnabled, false, 'legacy metadata-less deferred snapshot must be dropped when local write succeeds (ok:true)');

    env.pendingKeys.add('focusModeEnabled');
    env.deliver({ focusModeEnabled: true }); // legacy: no _sharedWriteMeta
    env.settleKey('focusModeEnabled', false, false);
    assert.equal(env.S.focusModeEnabled, true, 'legacy metadata-less deferred snapshot must still apply when local write fails (ok:false)');
  }
});

test('1B-B1c #706 #3 & #709 #2: Bus mirror merges per-key metadata monotonically without rolling back shared localStorage or emitting redundant writes', async () => {
  const settingsSrc = flatDomainScript(APP_SETTINGS_PATH);
  function createBusMirrorEnv(initialStorageObj) {
    const storage = new Map();
    if (initialStorageObj) {
      storage.set('project_neko_settings', JSON.stringify(initialStorageObj));
    }
    let setItemCalls = 0;
    const listeners = new Map();
    const pendingKeys = new Set();
    const storeSubscribers = new Set();
    let busHandler = null;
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
      document: { readyState: 'complete', getElementById() { return null; }, addEventListener() {} },
      localStorage: {
        getItem(k) { return storage.has(k) ? storage.get(k) : null; },
        setItem(k, v) {
          if (k === 'project_neko_settings') setItemCalls += 1;
          storage.set(k, String(v));
        },
        removeItem(k) { storage.delete(k); },
      },
      fetch() { return new Promise(() => {}); },
    };
    sandbox.window = {
      appState: {
        proactiveChatEnabled: true,
        proactiveVisionEnabled: true,
        focusModeEnabled: false,
        mergeMessagesEnabled: true,
        settingsHydrated: false,
      },
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      nekoCrossWindowBus: {
        subscribe(topic, fn) {
          if (topic === 'settings-sync') busHandler = fn;
          return () => {};
        },
        publish() { return { ok: true }; },
      },
      NekoSettingsStore: {
        isPending(k) { return pendingKeys.has(k); },
        subscribe(fn) { storeSubscribers.add(fn); return () => storeSubscribers.delete(fn); },
        notifyExternalChange() {},
        markHydrated() {},
        bindPersistenceBridge() {},
        markExplicitDirty() {},
      },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener() {},
      dispatchEvent(ev) {
        (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
        return true;
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });
    return {
      S: sandbox.window.appState,
      storage,
      pendingKeys,
      getSetItemCalls: () => setItemCalls,
      deliverBus(snapshot) {
        assert.ok(busHandler, 'settings-sync bus listener must be subscribed');
        busHandler({ payload: { kind: 'conversation-snapshot', snapshot } });
      },
      settleKey(key, value, ok) {
        pendingKeys.delete(key);
        for (const fn of [...storeSubscribers]) fn({ key, value, ok });
      },
    };
  }

  const now = Date.now();

    // (a) Empty isolated partition partial filter must NOT stamp rejected key's metadata, and deferred replay advances it cleanly.
  {
    const env = createBusMirrorEnv(null);
    env.storage.delete('project_neko_settings');
    env.pendingKeys.add('proactiveVisionEnabled');
    env.deliverBus({
      proactiveVisionEnabled: false,
      focusModeEnabled: true,
      _sharedWriteMeta: {
        writerId: 'peer-A',
        writeId: now + 1000,
        changedKeys: ['proactiveVisionEnabled', 'focusModeEnabled'],
        knownKeyWrites: {
          proactiveVisionEnabled: { writeId: now + 1000, writerId: 'peer-A' },
          focusModeEnabled: { writeId: now + 1000, writerId: 'peer-A' },
        },
        hydrated: true,
        serverMerged: true,
      },
    });
    const mirrored1 = JSON.parse(env.storage.get('project_neko_settings'));
    assert.equal(mirrored1.focusModeEnabled, true);
    assert.equal(Object.prototype.hasOwnProperty.call(mirrored1, 'proactiveVisionEnabled'), false, 'pending rejected key must not be written');
    assert.equal(Boolean(mirrored1._sharedWriteMeta.knownKeyWrites.proactiveVisionEnabled), false, 'rejected key metadata must NOT be stamped into empty partition');
    assert.deepEqual(mirrored1._sharedWriteMeta.changedKeys, ['focusModeEnabled']);

    // Now settle proactiveVisionEnabled as failed -> deferred replay writes it AND records its provenance.
    env.settleKey('proactiveVisionEnabled', true, false);
    const mirrored2 = JSON.parse(env.storage.get('project_neko_settings'));
    assert.equal(mirrored2.proactiveVisionEnabled, false);
    assert.equal(mirrored2._sharedWriteMeta.knownKeyWrites.proactiveVisionEnabled.writeId, now + 1000);
  }

  // (b) Existing isolated partition partial update advances _sharedWriteMeta.writeId & per-key token for accepted key while keeping rejected key intact.
  {
    const env = createBusMirrorEnv({
      proactiveVisionEnabled: true,
      focusModeEnabled: false,
      _sharedWriteMeta: {
        writerId: 'peer-old',
        writeId: now + 500,
        changedKeys: ['proactiveVisionEnabled'],
        knownKeyWrites: { proactiveVisionEnabled: { writeId: now + 500, writerId: 'peer-old' } },
        hydrated: true,
        serverMerged: true,
      },
    });
    env.pendingKeys.add('proactiveVisionEnabled');
    env.deliverBus({
      proactiveVisionEnabled: false,
      focusModeEnabled: true,
      _sharedWriteMeta: {
        writerId: 'peer-new',
        writeId: now + 2000,
        changedKeys: ['proactiveVisionEnabled', 'focusModeEnabled'],
        knownKeyWrites: {
          proactiveVisionEnabled: { writeId: now + 2000, writerId: 'peer-new' },
          focusModeEnabled: { writeId: now + 2000, writerId: 'peer-new' },
        },
        hydrated: true,
        serverMerged: true,
      },
    });
    const mirrored = JSON.parse(env.storage.get('project_neko_settings'));
    assert.equal(mirrored.focusModeEnabled, true);
    assert.equal(mirrored.proactiveVisionEnabled, true, 'pending key must remain untouched in storage');
    assert.equal(mirrored._sharedWriteMeta.writeId, now + 2000, 'partial update must advance envelope writeId');
    assert.equal(mirrored._sharedWriteMeta.knownKeyWrites.focusModeEnabled.writeId, now + 2000);
    assert.equal(mirrored._sharedWriteMeta.knownKeyWrites.proactiveVisionEnabled.writeId, now + 500, 'rejected key metadata must remain at prior version');
  }

  // (c) Same-partition fast writes (A:100 -> A:101) & concurrent (B:105 already carrying A:100): delayed Bus A:100 must NOT roll back localStorage and must emit 0 setItem calls!
  {
    const envFast = createBusMirrorEnv({
      proactiveChatEnabled: false,
      focusModeEnabled: false,
      _sharedWriteMeta: {
        writerId: 'peer-A',
        writeId: now + 101,
        changedKeys: ['proactiveChatEnabled'],
        knownKeyWrites: { proactiveChatEnabled: { writeId: now + 101, writerId: 'peer-A' } },
        hydrated: true,
        serverMerged: true,
      },
    });
    const writesBeforeFast = envFast.getSetItemCalls();
    envFast.deliverBus({
      proactiveChatEnabled: true,
      focusModeEnabled: false,
      _sharedWriteMeta: {
        writerId: 'peer-A',
        writeId: now + 100,
        changedKeys: ['proactiveChatEnabled'],
        knownKeyWrites: { proactiveChatEnabled: { writeId: now + 100, writerId: 'peer-A' } },
        hydrated: true,
        serverMerged: true,
      },
    });
    assert.equal(JSON.parse(envFast.storage.get('project_neko_settings')).proactiveChatEnabled, false, 'delayed Bus #100 must NOT roll back localStorage #101');
    assert.equal(envFast.getSetItemCalls(), writesBeforeFast, 'same-partition delayed Bus #100 must emit 0 redundant localStorage.setItem calls');

    const envConcurrent = createBusMirrorEnv({
      proactiveChatEnabled: true,
      mergeMessagesEnabled: false,
      _sharedWriteMeta: {
        writerId: 'peer-B',
        writeId: now + 105,
        changedKeys: ['mergeMessagesEnabled'],
        knownKeyWrites: {
          mergeMessagesEnabled: { writeId: now + 105, writerId: 'peer-B' },
          proactiveChatEnabled: { writeId: now + 100, writerId: 'peer-A' },
        },
        hydrated: true,
        serverMerged: true,
      },
    });
    const writesBeforeConc = envConcurrent.getSetItemCalls();
    envConcurrent.deliverBus({
      proactiveChatEnabled: true,
      mergeMessagesEnabled: true,
      _sharedWriteMeta: {
        writerId: 'peer-A',
        writeId: now + 100,
        changedKeys: ['proactiveChatEnabled'],
        knownKeyWrites: { proactiveChatEnabled: { writeId: now + 100, writerId: 'peer-A' } },
        hydrated: true,
        serverMerged: true,
      },
    });
    const afterConc = JSON.parse(envConcurrent.storage.get('project_neko_settings'));
    assert.equal(afterConc.mergeMessagesEnabled, false, 'delayed Bus A:100 must NOT roll back concurrent B:105');
    assert.equal(envConcurrent.getSetItemCalls(), writesBeforeConc, 'already-stored provenance token must emit 0 redundant localStorage.setItem calls');
  }
});

test('1B-B1c #706 #5a: isolated partition conversation-snapshot updates window.nekoSubtitleShared without Bus echo loop', () => {
  const settingsSrc = flatDomainScript(APP_SETTINGS_PATH);
  const subtitleSharedSrc = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'subtitle', 'subtitle-shared.js'), 'utf8');
  const storage = new Map();
  const listeners = new Map();
  const busSubscriptions = new Map();
  const busPublishes = [];

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
    navigator: { language: 'zh-CN' },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout(fn, ms) {
      const t = setTimeout(fn, ms);
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout,
    document: { readyState: 'complete', getElementById() { return null; }, addEventListener() {} },
    localStorage: {
      getItem(k) { return storage.has(k) ? storage.get(k) : null; },
      setItem(k, v) { storage.set(k, String(v)); },
      removeItem(k) { storage.delete(k); },
    },
    fetch() { return new Promise(() => {}); },
  };
  sandbox.window = {
    appState: { subtitleEnabled: false, userLanguage: 'zh', settingsHydrated: false },
    appConst: {},
    appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
    nekoCrossWindowBus: {
      subscribe(topic, fn) {
        if (!busSubscriptions.has(topic)) busSubscriptions.set(topic, []);
        busSubscriptions.get(topic).push(fn);
        return () => {};
      },
      publish(topic, payload) {
        busPublishes.push({ topic, payload });
        return { ok: true };
      },
    },
    scheduleProactiveChat() {},
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener() {},
    dispatchEvent(ev) {
      (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
      return true;
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(subtitleSharedSrc, sandbox, { filename: 'subtitle-shared.js' });
  vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });

  const publishesBefore = busPublishes.length;
  const now = Date.now();
  for (const fn of busSubscriptions.get('settings-sync') || []) {
    fn({
      payload: {
        kind: 'conversation-snapshot',
        snapshot: {
          subtitleEnabled: true,
          userLanguage: 'ja',
          _sharedWriteMeta: {
            writerId: 'peer-pet',
            writeId: now + 1000,
            changedKeys: ['subtitleEnabled', 'userLanguage'],
            knownKeyWrites: {
              subtitleEnabled: { writeId: now + 1000, writerId: 'peer-pet' },
              userLanguage: { writeId: now + 1000, writerId: 'peer-pet' },
            },
            hydrated: true,
            serverMerged: true,
          },
        },
      },
    });
  }

  const subState = sandbox.window.nekoSubtitleShared.getSettings();
  assert.equal(subState.subtitleEnabled, true, 'conversation-snapshot must sync subtitleEnabled into nekoSubtitleShared');
  assert.equal(subState.userLanguage, 'ja', 'conversation-snapshot must sync userLanguage into nekoSubtitleShared');
  assert.equal(storage.get('subtitleEnabled'), 'true');
  assert.equal(storage.get('userLanguage'), 'ja');
  assert.equal(busPublishes.length, publishesBefore, 'receiving conversation-snapshot must NOT echo subtitle-settings back over CrossWindowBus');
});

test('1B-B1c #731 #2a & #732 #1/#2: subtitle/settings dual-channel bidirectional monotonicity, zero split-brain, and server-authoritative mirror idempotency', () => {
  const settingsSrc = flatDomainScript(APP_SETTINGS_PATH);
  const storeSrc = flatDomainScript('static/app/app-settings-store.js');
  const subtitleSharedSrc = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'subtitle', 'subtitle-shared.js'), 'utf8');

  function createFullDualChannelEnv(initialEntries = []) {
    const storage = new Map(initialEntries);
    let setItemCalls = 0;
    const listeners = new Map();
    const busSubscriptions = new Map();
    const busPublishes = [];
    const localStorageObj = {
      getItem(k) { return storage.has(k) ? storage.get(k) : null; },
      setItem(k, v) { setItemCalls += 1; storage.set(k, String(v)); },
      removeItem(k) { storage.delete(k); },
    };
    const sandbox = {
      console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
      navigator: { language: 'zh-CN' },
      setInterval() { return 0; },
      clearInterval() {},
      setTimeout(fn, ms) {
        const t = setTimeout(fn, ms);
        if (t && typeof t.unref === 'function') t.unref();
        return t;
      },
      clearTimeout,
      document: { readyState: 'complete', getElementById() { return null; }, addEventListener() {} },
      localStorage: localStorageObj,
      fetch() { return new Promise(() => {}); },
    };
    sandbox.window = {
      location: { pathname: '/chat_full', origin: 'http://127.0.0.1:48911' },
      appState: { subtitleEnabled: false, userLanguage: 'zh', focusModeEnabled: false, settingsHydrated: false },
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      localStorage: localStorageObj,
      nekoCrossWindowBus: {
        subscribe(topic, fn) {
          if (!busSubscriptions.has(topic)) busSubscriptions.set(topic, []);
          busSubscriptions.get(topic).push(fn);
          return () => {};
        },
        publish(topic, payload) {
          busPublishes.push({ topic, payload });
          return { ok: true };
        },
      },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener() {},
      dispatchEvent(ev) {
        (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
        return true;
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(storeSrc, sandbox, { filename: 'app-settings-store.js' });
    vm.runInContext(subtitleSharedSrc, sandbox, { filename: 'subtitle-shared.js' });
    vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });
    const deliverBus = (payload) => {
      for (const fn of busSubscriptions.get('settings-sync') || []) {
        fn({ payload: JSON.parse(JSON.stringify(payload)) });
      }
    };
    return {
      win: sandbox.window,
      storage,
      deliverBus,
      busPublishes,
      getSetItemCalls: () => setItemCalls,
    };
  }

  // (1) #731 #2a (same-partition fast writes t100 -> t101): shared storage already has subtitleEnabled='false' at t101.
  // Delayed conversation-snapshot t100 (subtitleEnabled=true) must NOT roll back localStorage['subtitleEnabled']
  // or poison neko_subtitle_sync_meta_v1 with a fake Date.now() token that drops t101 subtitle-settings Bus!
  {
    const env = createFullDualChannelEnv([
      ['subtitleEnabled', 'false'],
      ['neko_subtitle_sync_meta_v1', JSON.stringify({
        keyWrites: { subtitleEnabled: { writeId: 101, writerId: 'WIN-B' } },
      })],
    ]);
    const writesBefore = env.getSetItemCalls();
    env.deliverBus({
      kind: 'conversation-snapshot',
      snapshot: {
        subtitleEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-B',
          writeId: 100,
          changedKeys: ['subtitleEnabled'],
          knownKeyWrites: { subtitleEnabled: { writeId: 100, writerId: 'WIN-B' } },
          hydrated: true,
          serverMerged: true,
        },
      },
    });
    assert.equal(env.storage.get('subtitleEnabled'), 'false', 'late t100 conversation-snapshot must NOT roll back t101 shared localStorage');
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleEnabled, false);
    assert.equal(env.win.appState.subtitleEnabled, false);
    const metaAfterLate = JSON.parse(env.storage.get('neko_subtitle_sync_meta_v1'));
    assert.equal(metaAfterLate.keyWrites.subtitleEnabled.writeId, 101, 'legacy neko_subtitle_sync_meta_v1 must remain untouched');
    assert.equal(env.storage.has('neko_subtitle_sync_meta_v1:subtitleEnabled'), false, 'per-key meta must NOT be poisoned with fake Date.now() token');

    // Newer subtitle-settings Bus (t101, false) still accepted cleanly and final state stays false/false.
    env.deliverBus({
      kind: 'subtitle-settings',
      persist: true,
      meta: { writeId: 101, writerId: 'WIN-B' },
      patch: { subtitleEnabled: false },
    });
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleEnabled, false);
    assert.equal(env.storage.get('subtitleEnabled'), 'false');
    assert.equal(env.getSetItemCalls(), writesBefore, 'stale t100 + matching t101 must perform 0 subtitle disk rewrites');
  }

  // (2) #732 #1 forward out-of-order on isolated partition: delayed conversation-snapshot(writeId=1000) arriving
  // at Date.now() >> 1005 must record exact per-key provenance tokens (NOT Date.now()), so subtitle-settings(writeId=1005) wins!
  {
    const env = createFullDualChannelEnv([]);
    env.deliverBus({
      kind: 'conversation-snapshot',
      snapshot: {
        subtitleEnabled: true,
        userLanguage: 'ja',
        _sharedWriteMeta: {
          writerId: 'WIN-B',
          writeId: 1000,
          changedKeys: ['subtitleEnabled'],
          knownKeyWrites: {
            subtitleEnabled: { writeId: 1000, writerId: 'WIN-B' },
            userLanguage: { writeId: 990, writerId: 'WIN-C' },
          },
          hydrated: true,
          serverMerged: true,
        },
      },
    });
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleEnabled, true);
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');
    const subEnabledMeta = JSON.parse(env.storage.get('neko_subtitle_sync_meta_v1:subtitleEnabled'));
    const userLangMeta = JSON.parse(env.storage.get('neko_subtitle_sync_meta_v1:userLanguage'));
    assert.deepEqual(subEnabledMeta.token, { writeId: 1000, writerId: 'WIN-B' }, 'must persist exact incoming subtitleEnabled token, not Date.now()');
    assert.deepEqual(userLangMeta.token, { writeId: 990, writerId: 'WIN-C' }, 'must persist distinct per-key userLanguage token');

    // Now subtitle-settings(writeId=1005, subtitleEnabled=false) arrives and MUST win over 1000!
    env.deliverBus({
      kind: 'subtitle-settings',
      persist: true,
      meta: { writeId: 1005, writerId: 'WIN-B' },
      patch: { subtitleEnabled: false },
    });
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleEnabled, false);
    assert.equal(env.win.appState.subtitleEnabled, false);
    assert.equal(env.win.NekoSettingsStore.get('subtitleEnabled'), false);
    assert.equal(env.storage.get('subtitleEnabled'), 'false');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');
  }

  // (3) #732 #1 reverse out-of-order on isolated partition (zero split-brain across S / NekoSettingsStore / project_neko_settings / nekoSubtitleShared):
  // subtitle-settings(writeId=1005, subtitleEnabled=true) arrives FIRST, then older conversation-snapshot(writeId=1000, subtitleEnabled=false)
  // carrying a newer userLanguage(writeId=1010, 'en') & focusModeEnabled=true arrives.
  {
    const env = createFullDualChannelEnv([]);
    // Clear boot-default project_neko_settings so the mirror output strictly reflects what Bus wrote.
    env.storage.delete('project_neko_settings');
    env.deliverBus({
      kind: 'subtitle-settings',
      persist: true,
      meta: { writeId: 1005, writerId: 'WIN-B' },
      patch: { subtitleEnabled: true },
    });
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleEnabled, true);
    assert.equal(env.win.appState.subtitleEnabled, true);
    assert.equal(env.win.NekoSettingsStore.get('subtitleEnabled'), true);

    env.deliverBus({
      kind: 'conversation-snapshot',
      snapshot: {
        subtitleEnabled: false,
        userLanguage: 'en',
        focusModeEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-B',
          writeId: 1010,
          changedKeys: ['userLanguage', 'focusModeEnabled'],
          knownKeyWrites: {
            subtitleEnabled: { writeId: 1000, writerId: 'WIN-B' },
            userLanguage: { writeId: 1010, writerId: 'WIN-B' },
            focusModeEnabled: { writeId: 1010, writerId: 'WIN-B' },
          },
          hydrated: true,
          serverMerged: true,
        },
      },
    });
    // Zero split-brain: all 4 stores preserve subtitleEnabled=true (writeId=1005)!
    assert.equal(env.win.appState.subtitleEnabled, true, 'appState must NOT be rolled back to false');
    assert.equal(env.win.NekoSettingsStore.get('subtitleEnabled'), true, 'NekoSettingsStore must NOT be rolled back to false');
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleEnabled, true, 'nekoSubtitleShared must NOT be rolled back to false');
    assert.equal(env.storage.get('subtitleEnabled'), 'true', 'localStorage subtitleEnabled must stay true');
    const mirrored = JSON.parse(env.storage.get('project_neko_settings'));
    assert.equal(Object.prototype.hasOwnProperty.call(mirrored, 'subtitleEnabled'), false, 'project_neko_settings mirror must NOT write stale subtitleEnabled=false');
    assert.equal(
      Object.prototype.hasOwnProperty.call(mirrored._sharedWriteMeta.knownKeyWrites || {}, 'subtitleEnabled'),
      false,
      'project_neko_settings mirror must NOT record stale subtitleEnabled provenance'
    );
    // Newer keys in the same snapshot still apply cleanly!
    assert.equal(env.win.appState.userLanguage, 'en');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'en');
    assert.equal(env.storage.get('userLanguage'), 'en');
    assert.equal(env.win.appState.focusModeEnabled, true);
    assert.equal(mirrored.focusModeEnabled, true);
  }

  // (4) #732 #2: _mergeMirroredSharedWriteMeta clears stale confirmedRevision:3 knownKeyWrites[key] when
  // server-authoritative serverRevision:5 wins, so repeating serverRevision:5 triggers 0 redundant setItem writes.
  {
    const env = createFullDualChannelEnv([
      ['project_neko_settings', JSON.stringify({
        focusModeEnabled: false,
        _sharedWriteMeta: {
          writerId: 'WIN-A',
          writeId: 1000,
          changedKeys: ['focusModeEnabled'],
          knownKeyWrites: {
            focusModeEnabled: { writeId: 1000, writerId: 'WIN-A', confirmedRevision: 3 },
          },
          serverKeyRevisions: { focusModeEnabled: 3 },
          hydrated: true,
          serverMerged: true,
        },
      })],
    ]);
    const rev5Payload = {
      kind: 'conversation-snapshot',
      snapshot: {
        focusModeEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-S',
          writeId: 2000,
          changedKeys: [],
          knownKeyWrites: {},
          serverRevision: 5,
          serverAuthoritativeKeys: ['focusModeEnabled'],
          serverKeyRevisions: { focusModeEnabled: 5 },
          hydrated: true,
          serverMerged: true,
        },
      },
    };
    env.deliverBus(rev5Payload);
    const afterFirst = JSON.parse(env.storage.get('project_neko_settings'));
    assert.equal(afterFirst.focusModeEnabled, true);
    assert.equal(
      Object.prototype.hasOwnProperty.call(afterFirst._sharedWriteMeta.knownKeyWrites, 'focusModeEnabled'),
      false,
      'stale confirmedRevision:3 token must be removed after serverRevision:5 wins'
    );
    assert.equal(afterFirst._sharedWriteMeta.serverRevision, 5);

    const writesBeforeRepeat = env.getSetItemCalls();
    // Re-deliver with a distinct writeId envelope at the SAME serverRevision:5 (bypass transport dedup to test mirror idempotency).
    const rev5Repeat = JSON.parse(JSON.stringify(rev5Payload));
    rev5Repeat.snapshot._sharedWriteMeta.writeId = 2001;
    rev5Repeat.snapshot._sharedWriteMeta.writerId = 'WIN-S2';
    env.deliverBus(rev5Repeat);
    assert.equal(env.getSetItemCalls(), writesBeforeRepeat, 're-delivering same serverRevision:5 snapshot must emit 0 redundant localStorage.setItem writes');
  }
});

test('1B-B1c Round 4 regression (#759 P1 #1): shared writeId floor prevents 50% tie split-brain, keeps same-ms total order, and propagates reverse saveNEKOSettings', async () => {
  const storeSrc = flatDomainScript('static/app/app-settings-store.js');
  const subtitleSharedSrc = fs.readFileSync(
    path.join(__dirname, '..', '..', 'static', 'subtitle', 'subtitle-shared.js'),
    'utf8'
  );
  const settingsSrc = flatDomainScript('static/app/app-settings.js');

  function createIsolatedCluster(fixedNow, randomSeqByWin) {
    const windows = new Map();
    const busLog = [];

    function createWindow(name, pathname, randomValues) {
      let randIdx = 0;
      const nextRand = () => {
        if (randIdx < randomValues.length) return randomValues[randIdx++];
        return 0.5;
      };
      const storage = new Map();
      const listeners = new Map();
      const busSubscriptions = new Map();
      const localStorageObj = {
        getItem(k) { return storage.has(k) ? storage.get(k) : null; },
        setItem(k, v) { storage.set(k, String(v)); },
        removeItem(k) { storage.delete(k); },
      };
      const FakeDate = class extends Date {
        static now() { return fixedNow(); }
      };
      const fakeMath = Object.create(Math);
      fakeMath.random = nextRand;
      const sandbox = {
        Date: FakeDate,
        Math: fakeMath,
        console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
        navigator: { language: 'zh-CN' },
        setInterval() { return 0; },
        clearInterval() {},
        setTimeout(fn, ms) {
          const t = setTimeout(fn, ms);
          if (t && typeof t.unref === 'function') t.unref();
          return t;
        },
        clearTimeout,
        document: { readyState: 'complete', getElementById() { return null; }, addEventListener() {} },
        localStorage: localStorageObj,
        fetch() { return new Promise(() => {}); },
      };
      sandbox.window = {
        location: { pathname, origin: 'http://127.0.0.1:48911' },
        appState: { subtitleEnabled: false, userLanguage: 'zh', focusModeEnabled: false, settingsHydrated: true },
        appConst: {},
        appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
        localStorage: localStorageObj,
        nekoCrossWindowBus: {
          subscribe(topic, fn) {
            if (!busSubscriptions.has(topic)) busSubscriptions.set(topic, []);
            busSubscriptions.get(topic).push(fn);
            return () => {};
          },
          publish(topic, payload) {
            const cloned = JSON.parse(JSON.stringify(payload));
            busLog.push({ from: name, topic, payload: cloned });
            for (const [peerName, peer] of windows.entries()) {
              if (peerName === name) continue;
              for (const fn of peer.busSubscriptions.get(topic) || []) {
                fn({ payload: JSON.parse(JSON.stringify(cloned)) });
              }
            }
            return { ok: true };
          },
        },
        scheduleProactiveChat() {},
        addEventListener(type, fn) {
          if (!listeners.has(type)) listeners.set(type, []);
          listeners.get(type).push(fn);
        },
        removeEventListener() {},
        dispatchEvent(ev) {
          (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
          return true;
        },
      };
      vm.createContext(sandbox);
      vm.runInContext(storeSrc, sandbox, { filename: `${name}-app-settings-store.js` });
      vm.runInContext(subtitleSharedSrc, sandbox, { filename: `${name}-subtitle-shared.js` });
      vm.runInContext(settingsSrc, sandbox, { filename: `${name}-app-settings.js` });
      const entry = { name, win: sandbox.window, storage, busSubscriptions };
      windows.set(name, entry);
      return entry;
    }

    const pet = createWindow('pet', '/', randomSeqByWin.pet);
    const chatFull = createWindow('chatFull', '/chat_full', randomSeqByWin.chatFull);
    // Keep hydrated so cross-window snapshots are not gated as unhydrated boot defaults.
    pet.win.appState.settingsHydrated = true;
    chatFull.win.appState.settingsHydrated = true;
    const broadcastExternal = (payload) => {
      const cloned = JSON.parse(JSON.stringify(payload));
      for (const peer of windows.values()) {
        for (const fn of peer.busSubscriptions.get('settings-sync') || []) {
          fn({ payload: JSON.parse(JSON.stringify(cloned)) });
        }
      }
    };
    return { pet, chatFull, busLog, broadcastExternal };
  }

  // (1A) Deterministic SUBTITLE_WRITER_ID_A > _SHARED_WRITER_ID_A (~50% real sessions):
  // NekoSettingsStore.set('subtitleEnabled', true) + same-ms second click must maintain strict
  // total order 1000 < 1001 < 1002 < 1003, mirror cleanly to /chat_full with zero split-brain,
  // and not launder subtitleEnabled into an unrelated save's changedKeys.
  {
    let now = 1000;
    // subtitle-shared loads before app-settings: give subtitle-shared 0.99 ('z...') and app-settings 0.01 ('0...').
    const cluster = createIsolatedCluster(() => now, {
      pet: [0.99, 0.01],
      chatFull: [0.5, 0.5],
    });
    cluster.busLog.length = 0;

    const r1 = await cluster.pet.win.NekoSettingsStore.set('subtitleEnabled', true);
    assert.equal(r1.ok, true);

    const sub1 = cluster.busLog.find((m) => m.from === 'pet' && m.payload.kind === 'subtitle-settings');
    const snap1 = cluster.busLog.find((m) => m.from === 'pet' && m.payload.kind === 'conversation-snapshot');
    assert.ok(sub1 && snap1, 'NekoSettingsStore.set(subtitleEnabled) must publish both channels');
    assert.equal(sub1.payload.meta.writeId, 1000);
    assert.equal(snap1.payload.snapshot._sharedWriteMeta.writeId, 1001, 'saveSettings writeId must strictly outrank subtitle-shared writeId');
    assert.ok(
      sub1.payload.meta.writerId > snap1.payload.snapshot._sharedWriteMeta.writerId,
      'test fixture must enforce SUBTITLE_WRITER_ID_A > _SHARED_WRITER_ID_A'
    );

    assert.equal(cluster.chatFull.win.appState.subtitleEnabled, true);
    assert.equal(cluster.chatFull.win.NekoSettingsStore.get('subtitleEnabled'), true);
    assert.equal(cluster.chatFull.win.nekoSubtitleShared.getSettings().subtitleEnabled, true);
    assert.equal(cluster.chatFull.storage.get('subtitleEnabled'), 'true');
    const mirrored1 = JSON.parse(cluster.chatFull.storage.get('project_neko_settings'));
    assert.equal(mirrored1.subtitleEnabled, true, '/chat_full project_neko_settings must mirror subtitleEnabled=true');

    // Unrelated save in /chat_full must NOT launder subtitleEnabled into changedKeys.
    const logLenBeforeUnrelated = cluster.busLog.length;
    cluster.chatFull.win.appState.focusModeEnabled = true;
    cluster.chatFull.win.saveNEKOSettings();
    const unrelatedSnap = cluster.busLog
      .slice(logLenBeforeUnrelated)
      .find((m) => m.from === 'chatFull' && m.payload.kind === 'conversation-snapshot');
    assert.ok(unrelatedSnap);
    assert.deepEqual(
      unrelatedSnap.payload.snapshot._sharedWriteMeta.changedKeys,
      ['focusModeEnabled'],
      'unrelated save in /chat_full must NOT include subtitleEnabled in changedKeys'
    );

    // Same-millisecond second click in pet (after resetting floor to verify 1000 < 1001 < 1002 < 1003 in isolation):
    const clusterRapid = createIsolatedCluster(() => 1000, {
      pet: [0.99, 0.01],
      chatFull: [0.5, 0.5],
    });
    clusterRapid.busLog.length = 0;
    await clusterRapid.pet.win.NekoSettingsStore.set('subtitleEnabled', true);
    await clusterRapid.pet.win.NekoSettingsStore.set('subtitleEnabled', false);
    const petWriteIds = clusterRapid.busLog
      .filter((m) => m.from === 'pet')
      .map((m) => (m.payload.kind === 'subtitle-settings'
        ? m.payload.meta.writeId
        : m.payload.snapshot._sharedWriteMeta.writeId));
    assert.deepEqual(petWriteIds, [1000, 1001, 1002, 1003], 'rapid same-ms toggles must yield strict total order 1000 < 1001 < 1002 < 1003');
    assert.equal(clusterRapid.chatFull.win.appState.subtitleEnabled, false);
    assert.equal(clusterRapid.chatFull.win.nekoSubtitleShared.getSettings().subtitleEnabled, false);
    assert.equal(clusterRapid.chatFull.storage.get('subtitleEnabled'), 'false');
    assert.equal(JSON.parse(clusterRapid.chatFull.storage.get('project_neko_settings')).subtitleEnabled, false);
  }

  // (1B) Remote window /subtitle sends subtitle-settings(true, writeId=1004) while Pet Date.now()=1000.
  // Pet then runs appState.subtitleEnabled = false; saveNEKOSettings(): must mint writeId=1005 > 1004,
  // include subtitleEnabled in changedKeys, update local meta, and converge /chat_full to false across all stores.
  {
    const cluster = createIsolatedCluster(() => 1000, {
      pet: [0.2, 0.8],
      chatFull: [0.5, 0.5],
    });
    cluster.broadcastExternal({
      kind: 'subtitle-settings',
      persist: true,
      meta: { writeId: 1004, writerId: 'SUB-REMOTE' },
      patch: { subtitleEnabled: true },
    });
    assert.equal(cluster.pet.win.appState.subtitleEnabled, true);
    assert.equal(cluster.pet.win.nekoSubtitleShared.getLatestWriteId(), 1004);
    assert.equal(cluster.chatFull.win.appState.subtitleEnabled, true);

    cluster.busLog.length = 0;
    cluster.pet.win.appState.subtitleEnabled = false;
    cluster.pet.win.saveNEKOSettings();

    const snap = cluster.busLog.find((m) => m.from === 'pet' && m.payload.kind === 'conversation-snapshot');
    assert.ok(snap);
    assert.equal(snap.payload.snapshot._sharedWriteMeta.writeId, 1005, 'saveNEKOSettings must floor _nextSharedWriteId by nekoSubtitleShared.getLatestWriteId()');
    assert.ok(
      snap.payload.snapshot._sharedWriteMeta.changedKeys.includes('subtitleEnabled'),
      'reversing a remote subtitle-bus-sync toggle must mark subtitleEnabled in changedKeys'
    );

    const petMeta = JSON.parse(cluster.pet.storage.get('neko_subtitle_sync_meta_v1:subtitleEnabled'));
    assert.equal(petMeta.token.writeId, 1005);
    assert.equal(cluster.pet.storage.get('subtitleEnabled'), 'false');

    assert.equal(cluster.chatFull.win.appState.subtitleEnabled, false);
    assert.equal(cluster.chatFull.win.NekoSettingsStore.get('subtitleEnabled'), false);
    assert.equal(cluster.chatFull.win.nekoSubtitleShared.getSettings().subtitleEnabled, false);
    assert.equal(cluster.chatFull.storage.get('subtitleEnabled'), 'false');
    assert.equal(JSON.parse(cluster.chatFull.storage.get('project_neko_settings')).subtitleEnabled, false);
    const chatMeta = JSON.parse(cluster.chatFull.storage.get('neko_subtitle_sync_meta_v1:subtitleEnabled'));
    assert.equal(chatMeta.token.writeId, 1005);
  }

  // (1C) Remote subtitle-settings(true, writeId=1004) followed by NekoSettingsStore.set('subtitleEnabled', false) at Date.now()=1000:
  // subtitle-settings mints 1005 and conversation-snapshot mints 1006, converging /chat_full project_neko_settings to false.
  {
    const cluster = createIsolatedCluster(() => 1000, {
      pet: [0.1, 0.9],
      chatFull: [0.5, 0.5],
    });
    cluster.broadcastExternal({
      kind: 'subtitle-settings',
      persist: true,
      meta: { writeId: 1004, writerId: 'SUB-REMOTE' },
      patch: { subtitleEnabled: true },
    });
    cluster.busLog.length = 0;
    const r = await cluster.pet.win.NekoSettingsStore.set('subtitleEnabled', false);
    assert.equal(r.ok, true);
    const subMsg = cluster.busLog.find((m) => m.from === 'pet' && m.payload.kind === 'subtitle-settings');
    const snapMsg = cluster.busLog.find((m) => m.from === 'pet' && m.payload.kind === 'conversation-snapshot');
    assert.equal(subMsg.payload.meta.writeId, 1005);
    assert.equal(snapMsg.payload.snapshot._sharedWriteMeta.writeId, 1006);
    assert.equal(JSON.parse(cluster.chatFull.storage.get('project_neko_settings')).subtitleEnabled, false);
    assert.equal(cluster.chatFull.win.nekoSubtitleShared.getSettings().subtitleEnabled, false);
  }
});

test('1B-B1c Round 5 regression (#778 P1 #1 & #2): subtitle-bus-sync increments cross-window mutation versions, clears confirmedRevision, cancels stale retry backoff, and boot GET gates subtitleBridge on acceptedSharedSettings', async () => {
  const storeSrc = flatDomainScript('static/app/app-settings-store.js');
  const subtitleSharedSrc = fs.readFileSync(
    path.join(__dirname, '..', '..', 'static', 'subtitle', 'subtitle-shared.js'),
    'utf8'
  );
  const settingsSrc = flatDomainScript('static/app/app-settings.js');

  function createServerSyncEnv(initialStorageEntries, fetchHandler) {
    const storage = new Map(initialStorageEntries || []);
    const listeners = new Map();
    const busSubscriptions = new Map();
    const bridgeCalls = [];
    let nextTimerId = 1;
    const activeTimers = new Map();
    const clearedTimers = new Set();

    const localStorageObj = {
      getItem(k) { return storage.has(k) ? storage.get(k) : null; },
      setItem(k, v) { storage.set(k, String(v)); },
      removeItem(k) { storage.delete(k); },
    };

    const sandbox = {
      console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
      navigator: { language: 'zh-CN' },
      setInterval() { return 0; },
      clearInterval() {},
      setTimeout(fn, ms) {
        const id = nextTimerId++;
        activeTimers.set(id, { fn, ms });
        return id;
      },
      clearTimeout(id) {
        if (activeTimers.has(id)) {
          activeTimers.delete(id);
          clearedTimers.add(id);
        }
      },
      document: { readyState: 'complete', visibilityState: 'visible', getElementById() { return null; }, addEventListener() {} },
      localStorage: localStorageObj,
      fetch(url, init) {
        return fetchHandler(String(url), init || {});
      },
    };
    sandbox.window = {
      location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
      appState: { subtitleEnabled: false, userLanguage: 'zh', focusModeEnabled: false, proactiveChatEnabled: true, settingsHydrated: false },
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      localStorage: localStorageObj,
      subtitleBridge: {
        setSubtitleEnabled(val) { bridgeCalls.push(['setSubtitleEnabled', val]); },
        setUserLanguage(val) { bridgeCalls.push(['setUserLanguage', val]); },
      },
      nekoCrossWindowBus: {
        subscribe(topic, fn) {
          if (!busSubscriptions.has(topic)) busSubscriptions.set(topic, []);
          busSubscriptions.get(topic).push(fn);
          return () => {};
        },
        publish() { return { ok: true }; },
      },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener() {},
      dispatchEvent(ev) {
        (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
        return true;
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(storeSrc, sandbox, { filename: 'app-settings-store.js' });
    vm.runInContext(subtitleSharedSrc, sandbox, { filename: 'subtitle-shared.js' });
    vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });
    const deliverSubtitleBus = (patch, writeId, writerId = 'SUB-WIN-B') => {
      const payload = {
        kind: 'subtitle-settings',
        persist: true,
        patch,
      };
      if (writeId !== null && writeId !== undefined) {
        payload.meta = { writeId, writerId };
      }
      for (const fn of busSubscriptions.get('settings-sync') || []) {
        fn({ payload });
      }
    };
    const flushMicrotasks = async () => {
      for (let i = 0; i < 8; i += 1) {
        await new Promise((r) => setImmediate(r));
      }
    };
    return {
      win: sandbox.window,
      storage,
      localStorageObj,
      bridgeCalls,
      activeTimers,
      clearedTimers,
      deliverSubtitleBus,
      flushMicrotasks,
    };
  }

  function makeJsonResponse(status, body, etag) {
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: {
        get(name) {
          return String(name).toLowerCase() === 'etag' ? (etag || null) : null;
        },
      },
      json: async () => body,
    };
  }

  // (1A + 1E) Boot GET in flight + subtitle-bus-sync from subtitle.html:
  // Boot GET returning stale { subtitleEnabled: false, userLanguage: 'en' } MUST NOT overwrite
  // Window A / disk OR call window.subtitleBridge.setSubtitleEnabled(false) / setUserLanguage('en').
  {
    let resolveBootGet = null;
    const env = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return new Promise((resolve) => { resolveBootGet = resolve; });
      }
      return Promise.resolve(makeJsonResponse(200, { success: true, settings: {}, revision: 1 }, '"conversation-settings-1"'));
    });
    await env.flushMicrotasks();
    assert.ok(resolveBootGet, 'boot GET must be in flight');

    env.deliverSubtitleBus({ subtitleEnabled: true, userLanguage: 'ja' }, Date.now() + 5000);
    assert.equal(env.win.appState.subtitleEnabled, true);
    assert.equal(env.win.appState.userLanguage, 'ja');
    assert.equal(env.storage.get('subtitleEnabled'), 'true');
    assert.equal(env.storage.get('userLanguage'), 'ja');

    resolveBootGet(makeJsonResponse(200, {
      success: true,
      revision: 1,
      settings: { subtitleEnabled: false, userLanguage: 'en', focusModeEnabled: true },
    }, '"conversation-settings-1"'));
    await env.flushMicrotasks();

    assert.equal(env.win.appState.subtitleEnabled, true, 'boot GET must not overwrite subtitle-bus-sync subtitleEnabled');
    assert.equal(env.win.appState.userLanguage, 'ja', 'boot GET must not overwrite subtitle-bus-sync userLanguage');
    assert.equal(env.storage.get('subtitleEnabled'), 'true');
    assert.equal(env.storage.get('userLanguage'), 'ja');
    assert.equal(env.win.appState.focusModeEnabled, true, 'unrelated boot GET keys still apply');
    assert.deepEqual(env.bridgeCalls, [], 'boot GET must NOT invoke subtitleBridge for keys rejected by cross-window mutation guard');
  }

  // (1B) Boot GET with cached rev 1 -> local pending edit -> superseded by subtitle-bus-sync ->
  // boot GET returns rev 2 (serverSnapshotNewerThanCurrent=true) with stale subtitleEnabled=true:
  // MUST NOT roll back subtitle-bus-sync's false!
  {
    let resolveBootGet = null;
    const env = createServerSyncEnv([
      ['project_neko_settings', JSON.stringify({
        subtitleEnabled: false,
        _sharedWriteMeta: {
          writerId: 'WIN-BOOT',
          writeId: 100,
          changedKeys: [],
          knownKeyWrites: {},
          serverRevision: 1,
          serverAuthoritativeKeys: ['subtitleEnabled'],
          serverKeyRevisions: { subtitleEnabled: 1 },
          hydrated: true,
          serverMerged: true,
        },
      })],
    ], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return new Promise((resolve) => { resolveBootGet = resolve; });
      }
      return new Promise(() => {});
    });
    await env.flushMicrotasks();
    assert.ok(resolveBootGet);

    // Local pending edit while boot GET is in flight.
    env.win.appState.subtitleEnabled = true;
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();

    // Window B supersedes via subtitle-bus-sync -> false.
    env.deliverSubtitleBus({ subtitleEnabled: false }, Date.now() + 5000);
    assert.equal(env.win.appState.subtitleEnabled, false);
    assert.equal(env.storage.get('subtitleEnabled'), 'false');

    // Boot GET arrives with rev 2 (serverSnapshotNewerThanCurrent=true) carrying true -> MUST stay false!
    resolveBootGet(makeJsonResponse(200, {
      success: true,
      revision: 2,
      settings: { subtitleEnabled: true },
    }, '"conversation-settings-2"'));
    await env.flushMicrotasks();

    assert.equal(env.win.appState.subtitleEnabled, false, 'serverSnapshotNewerThanCurrent boot GET must not revert superseded pending subtitle-bus-sync');
    assert.equal(env.storage.get('subtitleEnabled'), 'false');
    assert.deepEqual(env.bridgeCalls, [], 'subtitleBridge must not be called with rejected boot GET value');
  }

  // (1C) refreshFromServer() after a prior confirmed write at rev 1 + concurrent subtitle-bus-sync:
  // clearing _knownSharedKeyWrites prevents _confirmedValueSupersededOnServer from stripping protection at rev 2.
  {
    let getCount = 0;
    let resolveRefreshGet = null;
    const env = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          getCount += 1;
          if (getCount === 1) {
            return Promise.resolve(makeJsonResponse(200, {
              success: true,
              revision: 1,
              settings: { subtitleEnabled: true, userLanguage: 'zh', focusModeEnabled: false },
            }, '"conversation-settings-1"'));
          }
          return new Promise((resolve) => { resolveRefreshGet = resolve; });
        }
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, userLanguage: 'en', focusModeEnabled: false },
        }, '"conversation-settings-1"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();

    // Local edit confirmed at rev 1 -> stamps _knownSharedKeyWrites with confirmedRevision=1.
    env.win.appState.subtitleEnabled = false;
    env.win.appState.userLanguage = 'en';
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();

    // Launch refreshFromServer() -> while GET is in flight, Window B flips via subtitle-bus-sync.
    const refreshPromise = env.win.appSettings.refreshFromServer({ revision: 2 });
    await env.flushMicrotasks();
    assert.ok(resolveRefreshGet, 'refreshFromServer GET must be in flight');

    env.deliverSubtitleBus({ subtitleEnabled: true, userLanguage: 'ja' }, Date.now() + 5000);
    resolveRefreshGet(makeJsonResponse(200, {
      success: true,
      revision: 2,
      settings: { subtitleEnabled: false, userLanguage: 'en', focusModeEnabled: true },
    }, '"conversation-settings-2"'));
    await refreshPromise;
    await env.flushMicrotasks();

    assert.equal(env.win.appState.subtitleEnabled, true, 'refreshFromServer must preserve subtitle-bus-sync despite prior confirmedRevision=1');
    assert.equal(env.win.appState.userLanguage, 'ja', 'refreshFromServer must preserve subtitle-bus-sync userLanguage despite prior confirmedRevision=1');
    assert.equal(env.storage.get('subtitleEnabled'), 'true');
    assert.equal(env.storage.get('userLanguage'), 'ja');
    assert.equal(env.win.appState.focusModeEnabled, true);
  }

  // (1D) Unrelated save hitting 412 Conflict after prior confirmed write at rev 1 + subtitle-bus-sync:
  // 412 merge MUST NOT overwrite subtitleEnabled/userLanguage with stale rev 2 values, and the retry POST
  // MUST carry If-Match from the 412 response together with proactiveChatEnabled=false and preserved subtitle values.
  {
    let phase = 'boot';
    let conflictPostAttempt = 0;
    let retryPostReq = null;
    let resolveRetryPost = null;
    const env = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 1,
            settings: {
              subtitleEnabled: true,
              userLanguage: 'zh',
              proactiveChatEnabled: true,
              proactiveChatInterval: 30,
            },
          }, '"conversation-settings-1"'));
        }
        if (phase === 'boot') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 1,
            settings: JSON.parse(init.body || '{}'),
          }, '"conversation-settings-1"'));
        }
        if (phase === 'confirm-rev1') {
          // Confirm local write of subtitleEnabled=false, userLanguage='en' at rev 1.
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 1,
            settings: { subtitleEnabled: false, userLanguage: 'en', proactiveChatEnabled: true },
          }, '"conversation-settings-1"'));
        }
        conflictPostAttempt += 1;
        if (conflictPostAttempt === 1) {
          // Unrelated proactiveChatEnabled=false save hits 412 with server rev 2 holding stale false/'en'/true.
          return Promise.resolve(makeJsonResponse(412, {
            success: false,
            error: 'conflict',
            revision: 2,
            settings: { subtitleEnabled: false, userLanguage: 'en', proactiveChatEnabled: true },
          }, '"conversation-settings-2"'));
        }
        retryPostReq = {
          headers: Object.assign({}, init.headers || {}),
          body: JSON.parse(init.body || '{}'),
        };
        return new Promise((resolve) => {
          resolveRetryPost = resolve;
        });
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();

    phase = 'confirm-rev1';
    env.win.appState.subtitleEnabled = false;
    env.win.appState.userLanguage = 'en';
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();

    // Window B changes via subtitle-bus-sync -> true / 'ja'.
    env.deliverSubtitleBus({ subtitleEnabled: true, userLanguage: 'ja' }, Date.now() + 5000);
    assert.equal(env.win.appState.subtitleEnabled, true);
    assert.equal(env.win.appState.userLanguage, 'ja');

    // Unrelated edit triggers 412 Conflict -> pause retry POST to assert If-Match & payload BEFORE resolving!
    phase = 'conflict-save';
    env.win.proactiveChatEnabled = false;
    env.win.appState.proactiveChatEnabled = false;
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();

    assert.equal(conflictPostAttempt, 2, '412 must issue retry POST after merge');
    assert.ok(retryPostReq && typeof resolveRetryPost === 'function', 'retry POST must be paused for inspection');
    assert.equal(retryPostReq.headers['If-Match'], '"conversation-settings-2"', '412 retry POST must send rev 2 ETag from 412 response');
    assert.equal(retryPostReq.body.proactiveChatEnabled, false, '412 retry POST must include new proactiveChatEnabled=false');
    assert.equal(retryPostReq.body.subtitleEnabled, true, '412 retry POST must preserve subtitle-bus-sync subtitleEnabled=true');
    assert.equal(retryPostReq.body.userLanguage, 'ja', '412 retry POST must preserve subtitle-bus-sync userLanguage=ja');

    resolveRetryPost(makeJsonResponse(200, {
      success: true,
      revision: 3,
      settings: retryPostReq.body,
    }, '"conversation-settings-3"'));
    await env.flushMicrotasks();

    assert.equal(env.win.appState.proactiveChatEnabled, false);
    assert.equal(env.win.appState.subtitleEnabled, true, '412 merge must preserve subtitle-bus-sync subtitleEnabled');
    assert.equal(env.win.appState.userLanguage, 'ja', '412 merge must preserve subtitle-bus-sync userLanguage');
    assert.equal(env.storage.get('subtitleEnabled'), 'true');
    assert.equal(env.storage.get('userLanguage'), 'ja');
  }

  // (1F) Failed POST 500 schedules retry backoff timer -> subtitle-bus-sync supersedes the only pending key ->
  // retry backoff timer MUST be cancelled via _cancelFailedSyncRetry(true).
  {
    const env = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 1,
            settings: { subtitleEnabled: false },
          }, '"conversation-settings-1"'));
        }
        return Promise.resolve(makeJsonResponse(500, { success: false, error: 'server_error' }));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();

    env.win.appState.subtitleEnabled = true;
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();

    const retryTimersBefore = Array.from(env.activeTimers.entries()).filter(([, t]) => t.ms >= 1000);
    assert.ok(retryTimersBefore.length >= 1, 'failed POST 500 must schedule a retry backoff timer');
    const retryTimerId = retryTimersBefore[retryTimersBefore.length - 1][0];

    // Window B supersedes the sole pending key via subtitle-bus-sync -> retry timer must be cancelled!
    env.deliverSubtitleBus({ subtitleEnabled: false }, Date.now() + 5000);
    assert.equal(env.clearedTimers.has(retryTimerId), true, 'superseding last pending key via subtitle-bus-sync must cancel failed-sync retry backoff timer');
  }

  // (1G) Delayed queued storage event after a newer subtitle-bus-sync must NOT roll back appState
  // or fire neko-subtitle-settings-change to clobber pending writes / _knownSharedKeyWrites.
  {
    const env = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 1,
            settings: { subtitleEnabled: false, userLanguage: 'zh' },
          }, '"conversation-settings-1"'));
        }
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 2,
          settings: { subtitleEnabled: true, userLanguage: 'ja' },
        }, '"conversation-settings-2"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();

    // Newer subtitle-bus-sync sets subtitleEnabled=true, userLanguage='ja'.
    env.deliverSubtitleBus({ subtitleEnabled: true, userLanguage: 'ja' }, Date.now() + 5000);
    assert.equal(env.win.appState.subtitleEnabled, true);
    assert.equal(env.win.appState.userLanguage, 'ja');

    // Now a delayed queued storage event with stale false/'en' arrives -> must be completely ignored!
    env.win.dispatchEvent({
      type: 'storage',
      key: 'subtitleEnabled',
      newValue: 'false',
      storageArea: env.win.localStorage,
    });
    env.win.dispatchEvent({
      type: 'storage',
      key: 'userLanguage',
      newValue: 'en',
      storageArea: env.win.localStorage,
    });
    assert.equal(env.win.appState.subtitleEnabled, true, 'delayed storage event must NOT roll back subtitleEnabled');
    assert.equal(env.win.appState.userLanguage, 'ja', 'delayed storage event must NOT roll back userLanguage');
    assert.equal(env.storage.get('subtitleEnabled'), 'true');
    assert.equal(env.storage.get('userLanguage'), 'ja');
  }

  // (1H) pc=4952635840: after subtitle-bus-sync changes userLanguage='ja' (unconfirmed token retained in
  // _knownSharedKeyWrites without confirmedRevision), a delayed same-revision R serverAuthoritative
  // snapshot from Window C carrying stale userLanguage='en' MUST be rejected by _serverSnapshotIsOlderForKey!
  {
    let currentServerRev = 2;
    const env = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: currentServerRev,
            settings: { subtitleEnabled: false, userLanguage: 'en', proactiveChatEnabled: true },
          }, `"conversation-settings-${currentServerRev}"`));
        }
        currentServerRev += 1;
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: currentServerRev,
          settings: { subtitleEnabled: false, userLanguage: 'en', proactiveChatEnabled: true },
        }, `"conversation-settings-${currentServerRev}"`));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();
    assert.equal(env.win.appState.userLanguage, 'en');

    // Window B (subtitle.html) changes userLanguage to 'ja' via subtitle-bus-sync.
    const subWriteId = Date.now() + 5000;
    env.deliverSubtitleBus({ userLanguage: 'ja' }, subWriteId, 'SUB-WIN-B');
    assert.equal(env.win.appState.userLanguage, 'ja');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');

    // Delayed same-revision (R === currentServerRev) serverAuthoritative snapshot from Window C carrying stale 'en' arrives.
    env.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'en',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-C',
          writeId: subWriteId + 1000,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: currentServerRev },
          serverRevision: currentServerRev,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(env.win.appState.userLanguage, 'ja', 'delayed same-revision serverAuthoritative snapshot must NOT revert unconfirmed subtitle-bus-sync userLanguage');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');
    assert.equal(env.storage.get('userLanguage'), 'ja');
  }

  // (1I) #829 P1-4 (app-settings.js side): older, equal, or tokenless neko-subtitle-settings-change
  // must NOT downgrade S.userLanguage or strip confirmedRevision from _knownSharedKeyWrites.
  {
    let currentServerRev = 2;
    const env = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: currentServerRev,
            settings: { subtitleEnabled: false, userLanguage: 'en', proactiveChatEnabled: true },
          }, `"conversation-settings-${currentServerRev}"`));
        }
        currentServerRev += 1;
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: currentServerRev,
          settings: { subtitleEnabled: false, userLanguage: 'ja', proactiveChatEnabled: true },
        }, `"conversation-settings-${currentServerRev}"`));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();

    // Local save confirms userLanguage='ja' at currentServerRev with a known write token (confirmedRevision = currentServerRev).
    env.win.appState.userLanguage = 'ja';
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();
    const savedMeta = JSON.parse(env.storage.get('project_neko_settings') || '{}')._sharedWriteMeta;
    const confirmedWriteId = savedMeta.knownKeyWrites.userLanguage.writeId;
    const confirmedWriterId = savedMeta.knownKeyWrites.userLanguage.writerId;
    assert.equal(env.win.appState.userLanguage, 'ja');

    // (a) Older token event -> MUST NOT overwrite S.userLanguage or downgrade _knownSharedKeyWrites.
    env.win.dispatchEvent({
      type: 'neko-subtitle-settings-change',
      detail: {
        source: 'subtitle-bus-sync',
        changedKeys: ['userLanguage'],
        state: { userLanguage: 'en' },
        keyWriteTokens: { userLanguage: { writeId: confirmedWriteId - 10, writerId: 'SUB-OLD' } },
      },
    });
    assert.equal(env.win.appState.userLanguage, 'ja', 'older subtitle event must NOT downgrade S.userLanguage');

    // (b) Tokenless event -> MUST NOT overwrite S.userLanguage or delete confirmedRevision.
    env.win.dispatchEvent({
      type: 'neko-subtitle-settings-change',
      detail: {
        source: 'subtitle-bus-sync',
        changedKeys: ['userLanguage'],
        state: { userLanguage: 'en' },
      },
    });
    assert.equal(env.win.appState.userLanguage, 'ja', 'tokenless subtitle event must NOT downgrade S.userLanguage');

    // (c) Equal token event -> MUST NOT strip confirmedRevision from _knownSharedKeyWrites!
    env.win.dispatchEvent({
      type: 'neko-subtitle-settings-change',
      detail: {
        source: 'subtitle-bus-sync',
        changedKeys: ['userLanguage'],
        state: { userLanguage: 'ja' },
        keyWriteTokens: { userLanguage: { writeId: confirmedWriteId, writerId: confirmedWriterId } },
      },
    });
    // Proof confirmedRevision is STILL intact: a newer serverRevision (currentServerRev + 1) serverAuthoritative
    // snapshot MUST be accepted (if confirmedRevision had been stripped, _serverSnapshotIsOlderForKey would falsely block it!).
    env.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'ko',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-NEWER-REV',
          writeId: confirmedWriteId + 500,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: currentServerRev + 1 },
          serverRevision: currentServerRev + 1,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(env.win.appState.userLanguage, 'ko', 'confirmedRevision must stay intact after equal/older/tokenless subtitle events so newer server rev can supersede');
  }

  // (1J) #848 P1-1 end-to-end: bootKnownWrite seeds subtitle-shared memory floor AND syncAppState/store notify
  // are delegated to app-settings.js so stale or tokenless subtitle-bus-sync can NEVER corrupt window.appState
  // or promote stale values into subsequent unrelated saveNEKOSettings() POSTs.
  {
    const postedBodies = [];
    const env = createServerSyncEnv([
      ['userLanguage', 'ja'],
      ['project_neko_settings', JSON.stringify({
        subtitleEnabled: false,
        userLanguage: 'ja',
        mergeMessagesEnabled: false,
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'APP-MERGE',
          writeId: 550,
          changedKeys: [],
          knownKeyWrites: {
            userLanguage: { writeId: 500, writerId: 'APP-BOOT', confirmedRevision: 2 },
          },
          serverKeyRevisions: { userLanguage: 2 },
          serverRevision: 2,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      })],
    ], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 2,
            settings: { subtitleEnabled: false, userLanguage: 'ja', mergeMessagesEnabled: false, proactiveChatEnabled: true },
          }, '"conversation-settings-2"'));
        }
        const postedBody = JSON.parse(init.body);
        postedBodies.push(postedBody);
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 3,
          settings: postedBody,
        }, '"conversation-settings-3"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    // Disk meta must NOT have been forcibly written during loadSettings memory-only seed.
    assert.equal(env.storage.has('neko_subtitle_sync_meta_v1'), false, 'loadSettings memory-only seed must NOT write legacy disk meta');
    assert.equal(env.storage.has('neko_subtitle_sync_meta_v1:userLanguage'), false, 'loadSettings memory-only seed must NOT write per-key disk meta');
    await env.flushMicrotasks();
    assert.equal(env.win.appState.userLanguage, 'ja');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');
    assert.equal(env.storage.get('neko_subtitle_sync_meta_v1:userLanguage'), undefined, 'boot GET with writtenAuthKeys leaves userLanguage disk meta absent so memory seed is exercised');

    const storeNotifs = [];
    env.win.NekoSettingsStore.subscribe((ev) => storeNotifs.push({
      key: ev.key,
      value: ev.value,
      external: ev.external,
      appStateUserLanguage: env.win.appState.userLanguage,
    }));

    // (a) Stale Bus message (writeId 200 < 500) + unversioned positive control subtitleOpacity=66.
    env.deliverSubtitleBus({ userLanguage: 'en', subtitleOpacity: 66 }, 200, 'SUB-OLD');
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleOpacity, 66, 'positive control: unversioned opacity must apply');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja', 'seeded memory floor must reject stale Bus userLanguage=en @ 200');
    assert.equal(env.win.appState.userLanguage, 'ja', 'stale Bus must NOT touch appState.userLanguage');
    assert.equal(env.storage.get('userLanguage'), 'ja', 'stale Bus must NOT overwrite disk userLanguage');
    assert.equal(storeNotifs.some((e) => e.key === 'userLanguage'), false, 'rejected userLanguage must emit 0 store notifications');

    // (b) Tokenless Bus message + unversioned positive control subtitleFontSize=34.
    env.deliverSubtitleBus({ userLanguage: 'en', subtitleFontSize: 34 }, null);
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleFontSize, 34, 'positive control: unversioned fontSize must apply on tokenless Bus');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja', 'seeded memory floor must reject tokenless Bus userLanguage=en');
    assert.equal(env.win.appState.userLanguage, 'ja');
    assert.equal(storeNotifs.some((e) => e.key === 'userLanguage'), false);

    // (c) Defense-in-depth: even a direct updateSettings(source='subtitle-bus-sync') with stale token
    // MUST NOT call syncAppState before app-settings.js rejects it!
    env.win.nekoSubtitleShared.updateSettings(
      { userLanguage: 'en' },
      { persist: false, source: 'subtitle-bus-sync', syncWriteTokens: { userLanguage: { writeId: 200, writerId: 'SUB-OLD' } } },
    );
    assert.equal(env.win.appState.userLanguage, 'ja', 'delegateAppStateToAppSettings must prevent syncAppState from corrupting appState.userLanguage');
    assert.equal(storeNotifs.some((e) => e.key === 'userLanguage'), false, 'rejected direct subtitle-bus-sync must emit 0 store notifications for userLanguage');

    // (d) Subsequent unrelated local save must NOT promote stale 'en' into changedKeys or server POST!
    env.win.appState.mergeMessagesEnabled = true;
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();
    const savedObj = JSON.parse(env.storage.get('project_neko_settings') || '{}');
    assert.equal(savedObj.userLanguage, 'ja');
    assert.equal((savedObj._sharedWriteMeta.changedKeys || []).includes('userLanguage'), false, 'unrelated save must NOT mark userLanguage changed');
    assert.ok(postedBodies.length >= 1, 'unrelated save should POST mergeMessagesEnabled');
    for (const body of postedBodies) {
      assert.notEqual(body.userLanguage, 'en', 'server POST must NEVER contain rejected stale userLanguage=en');
    }
    assert.ok(
      postedBodies.some((body) => body.userLanguage === 'ja'),
      'at least one server POST must carry top-level userLanguage=ja',
    );

    // (e) Positive control: newer Bus write (writeId > 500) updates appState AND notifies NekoSettingsStore with the NEW value!
    storeNotifs.length = 0;
    const newerWriteId = env.win.nekoSubtitleShared.getLatestWriteId() + 100;
    env.deliverSubtitleBus({ userLanguage: 'ko' }, newerWriteId, 'SUB-NEW');
    assert.equal(env.win.appState.userLanguage, 'ko', 'newer Bus write must update appState.userLanguage');
    assert.equal(env.win.NekoSettingsStore.get('userLanguage'), 'ko');
    assert.deepEqual(
      storeNotifs.filter((e) => e.key === 'userLanguage'),
      [{ key: 'userLanguage', value: 'ko', external: true, appStateUserLanguage: 'ko' }],
      'app-settings.js must notify NekoSettingsStore AFTER updating S.userLanguage',
    );
  }

  // (1K) #848 P1-2 end-to-end: two-step localStorage write (value key first, meta key second) delivers
  // Step 2 write token to app-settings.js even when Step 1 already wrote the same value, shielding against
  // delayed rev=1 serverAuthoritative snapshots (both zero-precondition empty storage AND bootKnownWrite).
  {
    // Subcase A: brand-new empty localStorage (zero preconditions) + boot GET delayed rev=1 snapshot.
    let resolveBootGet = null;
    const env = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return new Promise((resolve) => { resolveBootGet = resolve; });
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    const storeNotifs = [];
    env.win.NekoSettingsStore.subscribe((ev) => {
      if (ev.key === 'userLanguage') storeNotifs.push(ev.value);
    });

    // Step 1: peer writes value key 'userLanguage' = 'ja' BEFORE writing neko_subtitle_sync_meta_v1.
    env.storage.set('userLanguage', 'ja');
    env.win.dispatchEvent({
      type: 'storage',
      key: 'userLanguage',
      newValue: 'ja',
      storageArea: env.localStorageObj,
    });
    assert.equal(env.win.appState.userLanguage, 'ja');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');
    assert.deepEqual(storeNotifs, ['ja'], 'Step 1 should notify NekoSettingsStore once with ja');

    // Step 2: peer writes neko_subtitle_sync_meta_v1 with { writeId: 100, writerId: 'SUB-PEER' }.
    const step2Meta = JSON.stringify({
      version: 1,
      keyWrites: { userLanguage: { writeId: 100, writerId: 'SUB-PEER' } },
    });
    env.storage.set('neko_subtitle_sync_meta_v1', step2Meta);
    env.win.dispatchEvent({
      type: 'storage',
      key: 'neko_subtitle_sync_meta_v1',
      newValue: step2Meta,
      storageArea: env.localStorageObj,
    });
    assert.deepEqual(storeNotifs, ['ja'], 'Step 2 token-only refresh must NOT emit duplicate store notification');

    // Now resolve boot GET with rev=1 (server has old userLanguage='zh') AND send a delayed rev=1 peer snapshot!
    resolveBootGet(makeJsonResponse(200, {
      success: true,
      revision: 1,
      settings: { subtitleEnabled: false, userLanguage: 'zh', proactiveChatEnabled: true },
    }, '"conversation-settings-1"'));
    await env.flushMicrotasks();

    env.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'zh',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-DELAYED-REV1',
          writeId: 500,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: 1 },
          serverRevision: 1,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(env.win.appState.userLanguage, 'ja', 'Subcase A: Step 2 token must shield appState.userLanguage against delayed rev=1 snapshot');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja', 'Subcase A: subtitle-shared must also keep ja');

    // Subcase B: upgrade window with bootKnownWrite { writeId: 150, confirmedRevision: 1 } and NO subtitle meta.
    const envB = createServerSyncEnv([
      ['userLanguage', 'en'],
      ['project_neko_settings', JSON.stringify({
        subtitleEnabled: false,
        userLanguage: 'en',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'APP-MERGE-OLD',
          writeId: 180,
          changedKeys: [],
          knownKeyWrites: {
            userLanguage: { writeId: 150, writerId: 'APP-OLD', confirmedRevision: 1 },
          },
          serverKeyRevisions: { userLanguage: 1 },
          serverRevision: 1,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      })],
    ], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, userLanguage: 'en', proactiveChatEnabled: true },
        }, '"conversation-settings-1"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await envB.flushMicrotasks();
    assert.equal(envB.win.appState.userLanguage, 'en');

    // Peer two-step write: Step 1 value 'ja' before meta, Step 2 meta @ writeId 200.
    envB.storage.set('userLanguage', 'ja');
    envB.win.dispatchEvent({
      type: 'storage',
      key: 'userLanguage',
      newValue: 'ja',
      storageArea: envB.localStorageObj,
    });
    const step2MetaB = JSON.stringify({
      version: 1,
      keyWrites: { userLanguage: { writeId: 200, writerId: 'SUB-PEER-B' } },
    });
    envB.storage.set('neko_subtitle_sync_meta_v1', step2MetaB);
    envB.win.dispatchEvent({
      type: 'storage',
      key: 'neko_subtitle_sync_meta_v1',
      newValue: step2MetaB,
      storageArea: envB.localStorageObj,
    });
    assert.equal(envB.win.appState.userLanguage, 'ja', 'Subcase B: Step 2 must apply ja to appState');
    assert.equal(envB.win.nekoSubtitleShared.getSettings().userLanguage, 'ja', 'Subcase B: Step 2 must apply ja to subtitle-shared');

    // Delayed rev=1 serverAuthoritative snapshot ('en') must be rejected!
    envB.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'en',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-REV1-B',
          writeId: 600,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: 1 },
          serverRevision: 1,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(envB.win.appState.userLanguage, 'ja', 'Subcase B: delayed rev=1 snapshot must NOT revert ja back to en');
    assert.equal(envB.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');
  }

  // (1L) #856 P1-1 end-to-end: all 3 inbound cross-window sync paths (Bus, meta storage, value storage)
  // emit token-only shared key refresh when token strictly advances on same value, with ZERO duplicates
  // when the same writeId arrives via both Storage and Bus.
  {
    // PROBE A1: Step 1 storage(userLanguage='ja', no meta) -> Bus(userLanguage='ja' @ writeId=100) BEFORE
    // Step 2 storage(meta @ writeId=100) -> delayed rev=1 ('zh') must NOT revert!
    let resolveBootA1 = null;
    const envA1 = createServerSyncEnv([], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return new Promise((resolve) => { resolveBootA1 = resolve; });
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    const eventsA1 = [];
    const storeNotifsA1 = [];
    envA1.win.addEventListener('neko-subtitle-settings-change', (ev) => eventsA1.push(ev.detail));
    envA1.win.NekoSettingsStore.subscribe((ev) => {
      if (ev.key === 'userLanguage') storeNotifsA1.push(ev.value);
    });

    envA1.storage.set('userLanguage', 'ja');
    envA1.win.dispatchEvent({
      type: 'storage',
      key: 'userLanguage',
      newValue: 'ja',
      storageArea: envA1.localStorageObj,
    });
    assert.equal(eventsA1.length, 1);
    assert.deepEqual(storeNotifsA1, ['ja']);

    // IPC Bus arrives BEFORE Step 2 meta storage event!
    envA1.deliverSubtitleBus({ userLanguage: 'ja' }, 100, 'SUB-PEER-A1');
    assert.equal(eventsA1.length, 2, 'PROBE A1: Bus strictly advancing writeId on same value must emit token-only refresh once');
    assert.equal(eventsA1[1].keyWriteTokens.userLanguage.writeId, 100);
    assert.deepEqual(storeNotifsA1, ['ja'], 'PROBE A1: token-only Bus refresh must NOT duplicate store notification');

    // Step 2 meta storage arrives after Bus with same writeId=100 -> must emit 0 duplicate events!
    const metaA1 = JSON.stringify({ version: 1, keyWrites: { userLanguage: { writeId: 100, writerId: 'SUB-PEER-A1' } } });
    envA1.storage.set('neko_subtitle_sync_meta_v1', metaA1);
    envA1.win.dispatchEvent({
      type: 'storage',
      key: 'neko_subtitle_sync_meta_v1',
      newValue: metaA1,
      storageArea: envA1.localStorageObj,
    });
    assert.equal(eventsA1.length, 2, 'PROBE A1: Step 2 meta with equal writeId=100 must emit 0 duplicate events');

    resolveBootA1(makeJsonResponse(200, {
      success: true,
      revision: 1,
      settings: { subtitleEnabled: false, userLanguage: 'zh', proactiveChatEnabled: true },
    }, '"conversation-settings-1"'));
    await envA1.flushMicrotasks();
    envA1.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'zh',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-REV1-A1',
          writeId: 500,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: 1 },
          serverRevision: 1,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(envA1.win.appState.userLanguage, 'ja', 'PROBE A1: appState must stay ja against delayed rev=1');
    assert.equal(envA1.win.nekoSubtitleShared.getSettings().userLanguage, 'ja', 'PROBE A1: subtitle-shared must stay ja');

    // PROBE A2: pure Bus same-value newer writeId=200 clears confirmedRevision=1 so rev=2 ('en') cannot overwrite!
    const envA2 = createServerSyncEnv([
      ['userLanguage', 'ja'],
      ['neko_subtitle_sync_meta_v1', JSON.stringify({ version: 1, keyWrites: { userLanguage: { writeId: 100, writerId: 'APP-A2' } } })],
      ['project_neko_settings', JSON.stringify({
        subtitleEnabled: false,
        userLanguage: 'ja',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'APP-MERGE-A2',
          writeId: 120,
          changedKeys: [],
          knownKeyWrites: { userLanguage: { writeId: 100, writerId: 'APP-A2', confirmedRevision: 1 } },
          serverKeyRevisions: { userLanguage: 1 },
          serverRevision: 1,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      })],
    ], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, userLanguage: 'ja', proactiveChatEnabled: true },
        }, '"conversation-settings-1"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await envA2.flushMicrotasks();
    const eventsA2 = [];
    const storeNotifsA2 = [];
    envA2.win.addEventListener('neko-subtitle-settings-change', (ev) => eventsA2.push(ev.detail));
    envA2.win.NekoSettingsStore.subscribe((ev) => {
      if (ev.key === 'userLanguage') storeNotifsA2.push(ev.value);
    });

    envA2.deliverSubtitleBus({ userLanguage: 'ja' }, 200, 'SUB-PEER-A2');
    assert.equal(eventsA2.length, 1, 'PROBE A2: Bus same-value writeId=200 > 100 must emit token-only refresh');
    assert.equal(storeNotifsA2.length, 0, 'PROBE A2: same-value token refresh must NOT emit store notification');
    // Re-delivering exact same writeId=200 via Bus MUST emit 0 duplicate events!
    envA2.deliverSubtitleBus({ userLanguage: 'ja' }, 200, 'SUB-PEER-A2');
    assert.equal(eventsA2.length, 1, 'PROBE A2: duplicate Bus delivery at equal writeId=200 must emit 0 events');

    // rev=2 serverAuthoritative ('en') must be blocked because writeId=200 is unconfirmed!
    envA2.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'en',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-REV2-A2',
          writeId: 600,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: 2 },
          serverRevision: 2,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(envA2.win.appState.userLanguage, 'ja', 'PROBE A2: rev=2 must NOT revert unconfirmed Bus writeId=200');
    assert.equal(envA2.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');

    // PROBE A3: value-key storage event reads diskToken=200 while memory already holds 'ja' @ 100,
    // then meta storage @ 200 AND Bus @ 200 arrive -> exactly 1 token-only refresh, 0 duplicates, rev=2 blocked!
    const envA3 = createServerSyncEnv([
      ['userLanguage', 'ja'],
      ['neko_subtitle_sync_meta_v1', JSON.stringify({ version: 1, keyWrites: { userLanguage: { writeId: 100, writerId: 'APP-A3' } } })],
      ['project_neko_settings', JSON.stringify({
        subtitleEnabled: false,
        userLanguage: 'ja',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'APP-MERGE-A3',
          writeId: 120,
          changedKeys: [],
          knownKeyWrites: { userLanguage: { writeId: 100, writerId: 'APP-A3', confirmedRevision: 1 } },
          serverKeyRevisions: { userLanguage: 1 },
          serverRevision: 1,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      })],
    ], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, userLanguage: 'ja', proactiveChatEnabled: true },
        }, '"conversation-settings-1"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await envA3.flushMicrotasks();
    const eventsA3 = [];
    envA3.win.addEventListener('neko-subtitle-settings-change', (ev) => eventsA3.push(ev.detail));

    const metaA3 = JSON.stringify({ version: 1, keyWrites: { userLanguage: { writeId: 200, writerId: 'SUB-PEER-A3' } } });
    envA3.storage.set('userLanguage', 'ja');
    envA3.storage.set('neko_subtitle_sync_meta_v1', metaA3);
    // Value-key storage event fires first with meta=200 already on disk!
    envA3.win.dispatchEvent({
      type: 'storage',
      key: 'userLanguage',
      newValue: 'ja',
      storageArea: envA3.localStorageObj,
    });
    assert.equal(eventsA3.length, 1, 'PROBE A3: value-key storage with diskToken=200 > 100 must emit token-only refresh');
    // Subsequent meta storage @ 200 AND Bus @ 200 MUST emit 0 duplicate events!
    envA3.win.dispatchEvent({
      type: 'storage',
      key: 'neko_subtitle_sync_meta_v1',
      newValue: metaA3,
      storageArea: envA3.localStorageObj,
    });
    envA3.deliverSubtitleBus({ userLanguage: 'ja' }, 200, 'SUB-PEER-A3');
    assert.equal(eventsA3.length, 1, 'PROBE A3: follow-up meta storage + Bus at same writeId=200 must emit 0 duplicates');

    envA3.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'en',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-REV2-A3',
          writeId: 600,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: 2 },
          serverRevision: 2,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(envA3.win.appState.userLanguage, 'ja', 'PROBE A3: rev=2 must NOT revert unconfirmed storage writeId=200');
    assert.equal(envA3.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');

    // PROBE A4 (pc=4955564305): current per-key record neko_subtitle_sync_meta_v1:userLanguage ({ token, value })
    // with same value 'ja' and newer token 250 > 100 MUST emit 1 subtitle event, 0 NekoSettingsStore notifications,
    // 0 duplicate events on follow-up Bus at same token 250, and shield against delayed rev=2 snapshot!
    const envA4 = createServerSyncEnv([
      ['userLanguage', 'ja'],
      ['neko_subtitle_sync_meta_v1:userLanguage', JSON.stringify({ token: { writeId: 100, writerId: 'APP-A4' }, value: 'ja' })],
      ['project_neko_settings', JSON.stringify({
        subtitleEnabled: false,
        userLanguage: 'ja',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'APP-MERGE-A4',
          writeId: 120,
          changedKeys: [],
          knownKeyWrites: { userLanguage: { writeId: 100, writerId: 'APP-A4', confirmedRevision: 1 } },
          serverKeyRevisions: { userLanguage: 1 },
          serverRevision: 1,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      })],
    ], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 1,
          settings: { subtitleEnabled: false, userLanguage: 'ja', proactiveChatEnabled: true },
        }, '"conversation-settings-1"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await envA4.flushMicrotasks();
    const eventsA4 = [];
    const storeNotifsA4 = [];
    envA4.win.addEventListener('neko-subtitle-settings-change', (ev) => eventsA4.push(ev.detail));
    envA4.win.NekoSettingsStore.subscribe((ev) => {
      if (ev.key === 'userLanguage') storeNotifsA4.push(ev);
    });

    const perKeyRecordA4 = JSON.stringify({
      token: { writeId: 250, writerId: 'SUB-PEER-A4' },
      value: 'ja',
    });
    envA4.storage.set('neko_subtitle_sync_meta_v1:userLanguage', perKeyRecordA4);
    envA4.win.dispatchEvent({
      type: 'storage',
      key: 'neko_subtitle_sync_meta_v1:userLanguage',
      newValue: perKeyRecordA4,
      storageArea: envA4.localStorageObj,
    });
    assert.equal(eventsA4.length, 1, 'PROBE A4: per-key record storage event with newer token=250 must emit 1 subtitle event');
    assert.equal(eventsA4[0].source, 'subtitle-storage-sync');
    assert.equal(eventsA4[0].keyWriteTokens.userLanguage.writeId, 250);
    assert.equal(storeNotifsA4.length, 0, 'PROBE A4: same-value per-key token refresh must emit 0 NekoSettingsStore notifications');

    envA4.deliverSubtitleBus({ userLanguage: 'ja' }, 250, 'SUB-PEER-A4');
    assert.equal(eventsA4.length, 1, 'PROBE A4: follow-up Bus at same token=250 must emit 0 duplicate subtitle events');
    assert.equal(storeNotifsA4.length, 0, 'PROBE A4: follow-up Bus at same token=250 must emit 0 store notifications');

    envA4.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'en',
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'WIN-REV2-A4',
          writeId: 600,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: 2 },
          serverRevision: 2,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(envA4.win.appState.userLanguage, 'ja', 'PROBE A4: rev=2 must NOT revert unconfirmed per-key storage writeId=250');
    assert.equal(envA4.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');
  }
});

test('1B-B1c Round 10 (#4950 CodeRabbit R2 #5/#6/Outside-diff & cloud-pr-review #2): failed localStorage write skips Bus publish, same-value token refresh preserves pending POST retry, partially-filtered peer snapshot does not suppress same-revision GET, and legacy meta-less snapshot respects subtitle token floor', async () => {
  const storeSrc = flatDomainScript('static/app/app-settings-store.js');
  const subtitleSharedSrc = fs.readFileSync(
    path.join(__dirname, '..', '..', 'static', 'subtitle', 'subtitle-shared.js'),
    'utf8'
  );
  const settingsSrc = flatDomainScript('static/app/app-settings.js');

  function makeJsonResponse(status, body, etag) {
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: {
        get(name) {
          return String(name).toLowerCase() === 'etag' ? (etag || null) : null;
        },
      },
      json: async () => body,
    };
  }

  function createR10Env(initialStorageEntries, fetchHandler, extraOpts = {}) {
    const storage = new Map(initialStorageEntries || []);
    const listeners = new Map();
    const busSubscriptions = new Map();
    const busPublishes = [];
    const warns = [];
    let nextTimerId = 1;
    const activeTimers = new Map();
    let throwOnSettingsSetItem = false;

    const localStorageObj = {
      getItem(k) { return storage.has(k) ? storage.get(k) : null; },
      setItem(k, v) {
        if (throwOnSettingsSetItem && k === 'project_neko_settings') {
          throw new Error('QuotaExceededError');
        }
        storage.set(k, String(v));
      },
      removeItem(k) { storage.delete(k); },
    };

    const sandbox = {
      console: {
        log() {},
        warn(...args) { warns.push(args); },
        error() {},
        debug() {},
        info() {},
      },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
      navigator: { language: 'zh-CN' },
      setInterval() { return 0; },
      clearInterval() {},
      setTimeout(fn, ms) {
        const id = nextTimerId++;
        activeTimers.set(id, { fn, ms });
        return id;
      },
      clearTimeout(id) { activeTimers.delete(id); },
      document: { readyState: 'complete', visibilityState: 'visible', getElementById() { return null; }, addEventListener() {} },
      localStorage: localStorageObj,
      fetch(url, init) {
        return fetchHandler(String(url), init || {});
      },
    };
    sandbox.window = {
      location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
      appState: Object.assign(
        { subtitleEnabled: false, userLanguage: 'zh', focusModeEnabled: false, proactiveChatEnabled: true, settingsHydrated: false },
        extraOpts.initialAppState || {},
      ),
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      localStorage: localStorageObj,
      subtitleBridge: { setSubtitleEnabled() {}, setUserLanguage() {} },
      nekoCrossWindowBus: {
        subscribe(topic, fn) {
          if (!busSubscriptions.has(topic)) busSubscriptions.set(topic, []);
          busSubscriptions.get(topic).push(fn);
          return () => {};
        },
        publish(topic, payload, opts) {
          busPublishes.push({ topic, payload, opts });
          return { ok: true };
        },
      },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener() {},
      dispatchEvent(ev) {
        (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
        return true;
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(storeSrc, sandbox, { filename: 'app-settings-store.js' });
    vm.runInContext(subtitleSharedSrc, sandbox, { filename: 'subtitle-shared.js' });
    vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });

    const deliverSubtitleBus = (patch, writeId, writerId = 'SUB-WIN-B') => {
      const payload = { kind: 'subtitle-settings', persist: true, patch };
      if (writeId !== null && writeId !== undefined) payload.meta = { writeId, writerId };
      for (const fn of busSubscriptions.get('settings-sync') || []) {
        fn({ payload });
      }
    };
    const flushMicrotasks = async () => {
      for (let i = 0; i < 8; i += 1) {
        await new Promise((r) => setImmediate(r));
      }
    };
    return {
      win: sandbox.window,
      storage,
      localStorageObj,
      busPublishes,
      warns,
      activeTimers,
      setThrowOnSettingsSetItem(v) { throwOnSettingsSetItem = !!v; },
      deliverSubtitleBus,
      flushMicrotasks,
    };
  }

  // (A) CR R2 #5 (4954019510): localStorage.setItem throwing in _writeSharedSettings must NOT publish
  // the unpersisted snapshot over CrossWindowBus, while still logging a warning and completing server POST!
  {
    const postedBodies = [];
    const env = createR10Env([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 1,
            settings: { proactiveChatEnabled: true, userLanguage: 'zh' },
          }, '"conversation-settings-1"'));
        }
        const parsed = JSON.parse(init.body);
        postedBodies.push(parsed);
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 2,
          settings: parsed,
        }, '"conversation-settings-2"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();
    assert.equal(env.win.appState.settingsHydrated, true);
    assert.equal(env.warns.length, 0);
    env.busPublishes.length = 0;
    env.warns.length = 0;

    env.setThrowOnSettingsSetItem(true);
    env.win.appState.proactiveChatEnabled = false;
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();

    const sharedBusPubs = env.busPublishes.filter(
      (p) => p.topic === 'settings-sync' && p.payload && p.payload.kind === 'conversation-snapshot',
    );
    assert.equal(sharedBusPubs.length, 0, 'failed localStorage.setItem must NOT broadcast conversation-snapshot over Bus');
    assert.ok(env.warns.length >= 1, 'failed localStorage.setItem must retain warning log');
    assert.equal(postedBodies.length, 1, 'saveSettings must still POST to server after localStorage.setItem failure');
    assert.equal(postedBodies[0].proactiveChatEnabled, false);

    // Positive control: once localStorage succeeds again, Bus broadcast resumes.
    env.setThrowOnSettingsSetItem(false);
    env.win.appState.proactiveChatEnabled = true;
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();
    const sharedBusPubsAfter = env.busPublishes.filter(
      (p) => p.topic === 'settings-sync' && p.payload && p.payload.kind === 'conversation-snapshot',
    );
    assert.ok(sharedBusPubsAfter.length >= 1, 'successful localStorage.setItem must broadcast conversation-snapshot over Bus');
  }

  // (B) CR R2 #6 (4954019520): same-value token refresh (subtitle-bus-sync AND subtitle-storage-sync)
  // must NOT delete _pendingSettingsKeys or cancel failed server POST retry; different-value update DOES cancel!
  {
    let failPosts = true;
    const postedBodies = [];
    const env = createR10Env([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 1,
            settings: { userLanguage: 'zh', subtitleEnabled: false },
          }, '"conversation-settings-1"'));
        }
        const parsed = JSON.parse(init.body);
        postedBodies.push(parsed);
        if (failPosts) {
          return Promise.resolve(makeJsonResponse(500, { success: false, error: 'db_down' }));
        }
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 2,
          settings: parsed,
        }, '"conversation-settings-2"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();
    assert.equal(env.win.appState.settingsHydrated, true);
    assert.equal(env.warns.length, 0);
    // Clear boot-time gate timeout timer so retry-timer assertions only observe saveNEKOSettings retries.
    env.activeTimers.clear();

    // Local user edits userLanguage='ja', POST fails 500 -> failed-sync retry timer is scheduled.
    env.win.appState.userLanguage = 'ja';
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 1);
    assert.equal(postedBodies[0].userLanguage, 'ja');
    const retryTimersBefore = Array.from(env.activeTimers.entries()).filter(([, t]) => t.ms >= 1000);
    assert.equal(retryTimersBefore.length, 1, 'failed POST must schedule retry timer');
    const originalRetryTimerId = retryTimersBefore[0][0];

    // (B1) Same-value Bus token refresh (ja @ higher writeId) -> MUST NOT cancel retry timer or clear pending!
    const nextWid1 = env.win.nekoSubtitleShared.getLatestWriteId() + 100;
    env.deliverSubtitleBus({ userLanguage: 'ja' }, nextWid1, 'SUB-PEER-1');
    const retryTimersAfterBus = Array.from(env.activeTimers.entries()).filter(([, t]) => t.ms >= 1000);
    assert.equal(retryTimersAfterBus.length, 1, 'same-value subtitle-bus-sync refresh must NOT cancel failed POST retry');
    assert.equal(retryTimersAfterBus[0][0], originalRetryTimerId, 'same-value Bus refresh must preserve original retry timer');

    // (B2) Same-value per-key storage token refresh (neko_subtitle_sync_meta_v1:userLanguage @ even higher writeId) ->
    // MUST actually deliver subtitle-storage-sync event at nextWid2 AND preserve exact original retry timer!
    const b2SubtitleEvents = [];
    env.win.addEventListener('neko-subtitle-settings-change', (ev) => b2SubtitleEvents.push(ev.detail));
    const nextWid2 = env.win.nekoSubtitleShared.getLatestWriteId() + 200;
    const perKeyRaw = JSON.stringify({
      token: { writeId: nextWid2, writerId: 'SUB-PEER-2' },
      value: 'ja',
    });
    env.storage.set('userLanguage', 'ja');
    env.storage.set('neko_subtitle_sync_meta_v1:userLanguage', perKeyRaw);
    env.win.dispatchEvent({
      type: 'storage',
      key: 'neko_subtitle_sync_meta_v1:userLanguage',
      newValue: perKeyRaw,
      storageArea: env.localStorageObj,
    });
    assert.equal(b2SubtitleEvents.length, 1, 'B2: newer per-key subtitle-storage-sync token must actually be applied, not ignored');
    assert.equal(b2SubtitleEvents[0].source, 'subtitle-storage-sync');
    assert.equal(b2SubtitleEvents[0].keyWriteTokens.userLanguage.writeId, nextWid2);
    const retryTimersAfterStorage = Array.from(env.activeTimers.entries()).filter(([, t]) => t.ms >= 1000);
    assert.equal(retryTimersAfterStorage.length, 1, 'same-value subtitle-storage-sync refresh must NOT cancel failed POST retry');
    assert.equal(retryTimersAfterStorage[0][0], originalRetryTimerId, 'B2: original retry timer must remain untouched (not replaced)');

    // Server recovers and retry timer fires -> POSTs userLanguage='ja' successfully!
    failPosts = false;
    const [retryId, retryObj] = retryTimersAfterStorage[0];
    env.activeTimers.delete(retryId);
    retryObj.fn();
    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 2, 'preserved retry timer must re-POST userLanguage=ja when server recovers');
    assert.equal(postedBodies[1].userLanguage, 'ja');

    // (B3) Control: different-value Bus update DOES clear pending key and cancel failed POST retry!
    failPosts = true;
    env.win.appState.userLanguage = 'ko';
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();
    assert.equal(Array.from(env.activeTimers.values()).filter((t) => t.ms >= 1000).length, 1);

    const nextWid3 = env.win.nekoSubtitleShared.getLatestWriteId() + 300;
    env.deliverSubtitleBus({ userLanguage: 'en' }, nextWid3, 'SUB-PEER-3');
    assert.equal(env.win.appState.userLanguage, 'en');
    assert.equal(
      Array.from(env.activeTimers.values()).filter((t) => t.ms >= 1000).length,
      0,
      'different-value subtitle-bus-sync superseding pending edit MUST cancel failed POST retry',
    );
  }

  // (C) CR R2 Outside diff (app-settings.js:4249-4255): peer rev 3 snapshot that had userLanguage filtered
  // updates CAS ETag/revision to 3 WITHOUT advancing _reconciledConversationSettingsRevision, so same-revision
  // WS notice refreshFromServer({ revision: 3 }) STILL issues GET rev 3, advances ETag watermark, and lets
  // subsequent rev 4 GET adopt userLanguage='ko'!
  {
    let serverRev = 2;
    let serverLang = 'zh';
    let getCount = 0;
    const postHeaders = [];
    const env = createR10Env([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          getCount += 1;
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: serverRev,
            settings: { userLanguage: serverLang, proactiveChatEnabled: true, subtitleEnabled: false },
          }, `"conversation-settings-${serverRev}"`));
        }
        postHeaders.push(init.headers || {});
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: serverRev + 1,
          settings: JSON.parse(init.body),
        }, `"conversation-settings-${serverRev + 1}"`));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();
    assert.equal(env.win.appState.settingsHydrated, true);
    assert.equal(env.warns.length, 0);
    assert.equal(getCount, 1);
    assert.equal(env.win.appState.userLanguage, 'zh');

    // Step 1: local window accepts unconfirmed subtitle userLanguage='ja'.
    const widJa = env.win.nekoSubtitleShared.getLatestWriteId() + 100;
    env.deliverSubtitleBus({ userLanguage: 'ja' }, widJa, 'SUB-JA');
    assert.equal(env.win.appState.userLanguage, 'ja');

    // Step 2: peer broadcasts rev 3 server-authoritative snapshot with userLanguage='ja' WITHOUT a confirmed token.
    // userLanguage is filtered out of `incoming` -> CAS revision advances to 3, reconciled revision MUST stay at 2!
    env.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'ja',
        proactiveChatEnabled: true,
        subtitleEnabled: false,
        _sharedWriteMeta: {
          writerId: 'PEER-REV3',
          writeId: widJa + 50,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: 3, proactiveChatEnabled: 3, subtitleEnabled: 3 },
          serverRevision: 3,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled', 'subtitleEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });

    // Step 3: WS notice { revision: 3 } arrives -> MUST NOT skip! Fetches GET rev 3 (server has 'ja'),
    // advancing userLanguage's ETag watermark and reconciled revision to 3!
    serverRev = 3;
    serverLang = 'ja';
    const refreshedRev3 = await env.win.appSettings.refreshFromServer({ revision: 3 });
    assert.equal(refreshedRev3, true, 'same-revision WS notice after partially-filtered peer snapshot MUST NOT skip GET');
    assert.equal(getCount, 2, 'must issue rev 3 GET to reconcile filtered userLanguage ETag watermark');

    // Duplicate rev 3 WS notice right after full GET reconciliation DOES skip!
    const skippedDupRev3 = await env.win.appSettings.refreshFromServer({ revision: 3 });
    assert.equal(skippedDupRev3, false, 'duplicate rev 3 notice after full GET reconciliation must be deduplicated');
    assert.equal(getCount, 2);

    // Step 4: rev 4 WS notice arrives with server userLanguage='ko' -> MUST adopt 'ko' (not pin stale 'ja')!
    serverRev = 4;
    serverLang = 'ko';
    const refreshedRev4 = await env.win.appSettings.refreshFromServer({ revision: 4 });
    assert.equal(refreshedRev4, true);
    assert.equal(getCount, 3);
    assert.equal(env.win.appState.userLanguage, 'ko', 'rev 4 GET must adopt server userLanguage=ko once rev 3 reconciled watermark');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ko');

    // Verify CAS If-Match uses rev 4 on next save (proving CAS revision tracking remained intact).
    env.win.appState.proactiveChatEnabled = false;
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();
    assert.equal(postHeaders.length, 1);
    assert.equal(postHeaders[0]['If-Match'], '"conversation-settings-4"');

    // (C2) pc=4955564318: isolated environment proving partially-filtered peer rev 3 snapshot ITSELF
    // advances CAS ETag to rev 3 BEFORE any rev 3 GET runs!
    const c2PostHeaders = [];
    let c2GetCount = 0;
    const envC2 = createR10Env([], (url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          c2GetCount += 1;
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 2,
            settings: { userLanguage: 'zh', proactiveChatEnabled: true, subtitleEnabled: false },
          }, '"conversation-settings-2"'));
        }
        c2PostHeaders.push(Object.assign({}, init.headers || {}));
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 4,
          settings: JSON.parse(init.body),
        }, '"conversation-settings-4"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await envC2.flushMicrotasks();
    assert.equal(c2GetCount, 1);

    const c2WidJa = envC2.win.nekoSubtitleShared.getLatestWriteId() + 100;
    envC2.deliverSubtitleBus({ userLanguage: 'ja' }, c2WidJa, 'SUB-C2');
    envC2.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'ja',
        proactiveChatEnabled: true,
        subtitleEnabled: false,
        _sharedWriteMeta: {
          writerId: 'PEER-REV3-C2',
          writeId: c2WidJa + 50,
          changedKeys: [],
          knownKeyWrites: {},
          serverKeyRevisions: { userLanguage: 3, proactiveChatEnabled: 3, subtitleEnabled: 3 },
          serverRevision: 3,
          serverAuthoritativeKeys: ['userLanguage', 'proactiveChatEnabled', 'subtitleEnabled'],
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    // Trigger local save BEFORE any rev 3 GET -> first POST MUST already use If-Match rev 3!
    envC2.win.proactiveChatEnabled = false;
    envC2.win.appState.proactiveChatEnabled = false;
    envC2.win.saveNEKOSettings();
    await envC2.flushMicrotasks();
    assert.equal(c2GetCount, 1, 'C2: no extra GET ran before save');
    assert.equal(c2PostHeaders.length, 1);
    assert.equal(c2PostHeaders[0]['If-Match'], '"conversation-settings-3"', 'C2: partially-filtered peer rev 3 snapshot must directly advance CAS If-Match to rev 3');
  }

  // (D) cloud-pr-review R1 optional #2 (app-settings.js:4207): legacy meta-less snapshot must NOT overwrite
  // appState.userLanguage when nekoSubtitleShared already holds a write token, keeping both stores in sync!
  {
    const env = createR10Env([], (url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 1,
          settings: { userLanguage: 'zh', proactiveChatEnabled: true, subtitleEnabled: false },
        }, '"conversation-settings-1"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();
    assert.equal(env.win.appState.settingsHydrated, true);
    assert.equal(env.warns.length, 0);

    const wid = env.win.nekoSubtitleShared.getLatestWriteId() + 100;
    env.deliverSubtitleBus({ userLanguage: 'ja', subtitleEnabled: true }, wid, 'SUB-NEW');
    assert.equal(env.win.appState.userLanguage, 'ja');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');

    // Legacy window writes project_neko_settings WITHOUT _sharedWriteMeta trying to revert userLanguage & subtitleEnabled.
    env.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'en',
        subtitleEnabled: false,
        proactiveChatEnabled: false,
      }),
    });
    assert.equal(env.win.appState.userLanguage, 'ja', 'meta-less legacy snapshot must NOT diverge appState.userLanguage from nekoSubtitleShared');
    assert.equal(env.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');
    assert.equal(env.win.appState.subtitleEnabled, true, 'meta-less legacy snapshot must NOT diverge appState.subtitleEnabled from nekoSubtitleShared');
    assert.equal(env.win.nekoSubtitleShared.getSettings().subtitleEnabled, true);
    assert.equal(env.win.appState.proactiveChatEnabled, false, 'positive control: non-subtitle key in legacy snapshot still applies');
  }
});

test('1B-B1c Round 15 (#4950 cloud-pr-review pc=4955518168 & CodeRabbit R3 pc=4955564258): subtitleBridge IPC persistence after cross-window baseline roll AND pre-pending subtitle token filtering', async () => {
  const storeSrc = flatDomainScript('static/app/app-settings-store.js');
  const subtitleSharedSrc = fs.readFileSync(
    path.join(__dirname, '..', '..', 'static', 'subtitle', 'subtitle-shared.js'),
    'utf8',
  );
  const settingsSrc = flatDomainScript('static/app/app-settings.js');
  const subtitleSrc = fs.readFileSync(
    path.join(__dirname, '..', '..', 'static', 'subtitle', 'subtitle.js'),
    'utf8',
  );

  function makeJsonResponse(status, body, etag) {
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: {
        get(name) {
          return String(name).toLowerCase() === 'etag' ? (etag || null) : null;
        },
      },
      json: async () => body,
    };
  }

  function createFullSubtitleEnv(fetchHandler, extraOpts = {}) {
    const storage = new Map(extraOpts.initialStorage || []);
    const listeners = new Map();
    const busSubscriptions = new Map();
    const activeTimers = new Map();
    const clearedTimers = new Set();
    let nextTimerId = 1;

    const localStorageObj = {
      getItem(k) { return storage.has(k) ? storage.get(k) : null; },
      setItem(k, v) { storage.set(k, String(v)); },
      removeItem(k) { storage.delete(k); },
    };

    const sandbox = {
      console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init ? init.detail : undefined; } },
      navigator: { language: 'zh-CN' },
      AbortController,
      setInterval() { return 0; },
      clearInterval() {},
      setTimeout(fn, ms) {
        const id = nextTimerId++;
        activeTimers.set(id, { fn, ms });
        return id;
      },
      clearTimeout(id) {
        if (activeTimers.has(id)) {
          activeTimers.delete(id);
          clearedTimers.add(id);
        }
      },
      document: {
        readyState: 'complete',
        visibilityState: 'visible',
        body: { classList: { contains() { return false; }, add() {}, remove() {}, toggle() {} } },
        getElementById() { return null; },
        querySelector() { return null; },
        addEventListener() {},
      },
      localStorage: localStorageObj,
      fetch(url, init) {
        return fetchHandler(String(url), init || {});
      },
    };
    sandbox.window = {
      location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
      appState: Object.assign(
        { subtitleEnabled: true, userLanguage: 'zh', proactiveChatEnabled: true, focusModeEnabled: false, settingsHydrated: false },
        extraOpts.initialAppState || {},
      ),
      appConst: {},
      appUtils: { mapRenderQualityToFollowPerf() { return 'medium'; } },
      localStorage: localStorageObj,
      nekoCrossWindowBus: {
        subscribe(topic, fn) {
          if (!busSubscriptions.has(topic)) busSubscriptions.set(topic, []);
          busSubscriptions.get(topic).push(fn);
          return () => {};
        },
        publish() { return { ok: true }; },
      },
      scheduleProactiveChat() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener() {},
      dispatchEvent(ev) {
        (listeners.get(ev.type) || []).slice().forEach((fn) => fn(ev));
        return true;
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(storeSrc, sandbox, { filename: 'app-settings-store.js' });
    vm.runInContext(subtitleSharedSrc, sandbox, { filename: 'subtitle-shared.js' });
    if (extraOpts.loadSubtitleFirst) {
      vm.runInContext(subtitleSrc, sandbox, { filename: 'subtitle.js' });
      vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });
    } else {
      vm.runInContext(settingsSrc, sandbox, { filename: 'app-settings.js' });
      vm.runInContext(subtitleSrc, sandbox, { filename: 'subtitle.js' });
    }

    const deliverSubtitleBus = (patch, writeId, writerId = 'SUB-WIN-STANDALONE') => {
      const payload = { kind: 'subtitle-settings', persist: true, patch };
      if (writeId !== null && writeId !== undefined) payload.meta = { writeId, writerId };
      for (const fn of busSubscriptions.get('settings-sync') || []) {
        fn({ payload });
      }
    };
    const flushMicrotasks = async () => {
      for (let i = 0; i < 8; i += 1) {
        await new Promise((r) => setImmediate(r));
      }
    };
    return {
      win: sandbox.window,
      storage,
      localStorageObj,
      activeTimers,
      clearedTimers,
      deliverSubtitleBus,
      flushMicrotasks,
    };
  }

  // (A) pc=4955518168: Standalone subtitle window writes via storage/Bus BEFORE Electron IPC reaches Pet ->
  // Pet's neko-subtitle-settings-change rolls _settingsBaseline to the new value ->
  // Pet IPC calls subtitleBridge.setUserLanguage('ja') / setSubtitleEnabled(false) + saveSettings() ->
  // MUST STILL mark key dirty/pending, POST to /api/config/conversation-settings, stamp changedKeys,
  // and schedule retry if POST fails! Also verifies boot GET merge does NOT spuriously mark dirty or POST.
  {
    const postedBodies = [];
    let failNextPost = false;
    let rev = 1;
    const env = createFullSubtitleEnv((url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: rev,
            settings: { subtitleEnabled: true, userLanguage: 'zh', proactiveChatEnabled: true },
          }, `"conversation-settings-${rev}"`));
        }
        const parsed = JSON.parse(init.body || '{}');
        postedBodies.push(parsed);
        if (failNextPost) {
          return Promise.resolve(makeJsonResponse(500, { success: false, error: 'db_down' }));
        }
        rev += 1;
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: rev,
          settings: parsed,
        }, `"conversation-settings-${rev}"`));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    }, { loadSubtitleFirst: true });

    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 0, 'boot GET merge calling subtitleBridge with persist:false must NOT trigger POST');
    assert.equal(env.win.appState.subtitleEnabled, true);
    assert.equal(env.win.appState.userLanguage, 'zh');

    // Control: unrelated save right after boot GET must NOT falsely mark subtitleEnabled/userLanguage changed!
    env.win.proactiveChatEnabled = false;
    env.win.appState.proactiveChatEnabled = false;
    env.win.appSettings.saveSettings();
    await env.flushMicrotasks();
    const afterUnrelated = JSON.parse(env.storage.get('project_neko_settings') || '{}');
    assert.equal((afterUnrelated._sharedWriteMeta.changedKeys || []).includes('subtitleEnabled'), false);
    assert.equal((afterUnrelated._sharedWriteMeta.changedKeys || []).includes('userLanguage'), false);
    postedBodies.length = 0;

    // Case A1 (post-merge setUserLanguage): subtitle-storage-sync arrives FIRST rolling baseline to 'ja',
    // then Electron IPC invokes subtitleBridge.setUserLanguage('ja') -> MUST POST userLanguage='ja' & mark changedKeys!
    const wid1 = env.win.nekoSubtitleShared.getLatestWriteId() + 100;
    const perKeyJa = JSON.stringify({ token: { writeId: wid1, writerId: 'SUB-STANDALONE' }, value: 'ja' });
    env.storage.set('userLanguage', 'ja');
    env.storage.set('neko_subtitle_sync_meta_v1:userLanguage', perKeyJa);
    env.win.dispatchEvent({
      type: 'storage',
      key: 'neko_subtitle_sync_meta_v1:userLanguage',
      newValue: perKeyJa,
      storageArea: env.localStorageObj,
    });
    assert.equal(env.win.appState.userLanguage, 'ja', 'storage event reached Pet first');

    env.win.subtitleBridge.setUserLanguage('ja');
    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 1, 'pc=4955518168: setUserLanguage after cross-window baseline roll MUST POST to server');
    assert.equal(postedBodies[0].userLanguage, 'ja');
    const savedA1 = JSON.parse(env.storage.get('project_neko_settings') || '{}');
    assert.equal((savedA1._sharedWriteMeta.changedKeys || []).includes('userLanguage'), true, 'pc=4955518168: changedKeys must include userLanguage');

    // Case A2 (post-merge setSubtitleEnabled(false) + saveSettings(), matching pet-window-bridge.js:344-353):
    // subtitle-bus-sync arrives FIRST rolling baseline to false, then IPC calls setSubtitleEnabled(false) + saveSettings()!
    postedBodies.length = 0;
    const wid2 = env.win.nekoSubtitleShared.getLatestWriteId() + 100;
    env.deliverSubtitleBus({ subtitleEnabled: false }, wid2, 'SUB-STANDALONE');
    assert.equal(env.win.appState.subtitleEnabled, false);

    env.win.subtitleBridge.setSubtitleEnabled(false, { source: 'subtitle-window-toggle' });
    env.win.appSettings.saveSettings();
    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 1, 'pc=4955518168: setSubtitleEnabled(false)+saveSettings after Bus baseline roll MUST POST to server');
    assert.equal(postedBodies[0].subtitleEnabled, false);
    const savedA2 = JSON.parse(env.storage.get('project_neko_settings') || '{}');
    assert.equal((savedA2._sharedWriteMeta.changedKeys || []).includes('subtitleEnabled'), true, 'pc=4955518168: changedKeys must include subtitleEnabled');

    // Case A3 (failed POST 500 + retry recovery after cross-window baseline roll):
    postedBodies.length = 0;
    env.activeTimers.clear();
    failNextPost = true;
    const wid3 = env.win.nekoSubtitleShared.getLatestWriteId() + 100;
    env.deliverSubtitleBus({ userLanguage: 'ko' }, wid3, 'SUB-STANDALONE');
    assert.equal(env.win.appState.userLanguage, 'ko');

    env.win.subtitleBridge.setUserLanguage('ko');
    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 1);
    assert.equal(postedBodies[0].userLanguage, 'ko');
    const retryEntries = Array.from(env.activeTimers.entries()).filter(([, t]) => t.ms >= 1000);
    assert.equal(retryEntries.length, 1, 'pc=4955518168: failed POST after baseline roll must still keep userLanguage pending and arm retry');
    failNextPost = false;
    const [retryId, retryObj] = retryEntries[0];
    env.activeTimers.delete(retryId);
    retryObj.fn();
    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 2, 'retry must re-POST userLanguage=ko upon recovery');
    assert.equal(postedBodies[1].userLanguage, 'ko');
  }

  // Case A4 (pre-merge: boot GET still pending so _settingsMergedFromServer === false):
  // subtitle-bus-sync sets userLanguage='ko' & subtitleEnabled=false BEFORE boot GET resolves,
  // then IPC invokes setUserLanguage('ko') & setSubtitleEnabled(false) + saveSettings() ->
  // MUST send dirty-only pre-merge POST and shield both keys from stale boot GET ('zh', true)!
  {
    let resolveBootGet = null;
    const postedBodies = [];
    const envPre = createFullSubtitleEnv((url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return new Promise((resolve) => { resolveBootGet = resolve; });
        }
        const parsed = JSON.parse(init.body || '{}');
        postedBodies.push(parsed);
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 2,
          settings: Object.assign({ subtitleEnabled: false, userLanguage: 'ko', proactiveChatEnabled: true }, parsed),
        }, '"conversation-settings-2"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    }, { loadSubtitleFirst: true });

    const widPre = envPre.win.nekoSubtitleShared.getLatestWriteId() + 100;
    envPre.deliverSubtitleBus({ userLanguage: 'ko', subtitleEnabled: false }, widPre, 'SUB-PRE-MERGE');
    assert.equal(envPre.win.appState.userLanguage, 'ko');
    assert.equal(envPre.win.appState.subtitleEnabled, false);

    envPre.win.subtitleBridge.setUserLanguage('ko');
    envPre.win.subtitleBridge.setSubtitleEnabled(false, { source: 'subtitle-window-toggle' });
    envPre.win.appSettings.saveSettings();
    // Advance boot-GET wait gate timer (boot GET is still pending, so _settingsMergedFromServer stays false)
    // to exercise the pre-merge dirty-only POST path!
    for (const [tid, tobj] of Array.from(envPre.activeTimers.entries())) {
      if (tobj.ms >= 1000) {
        envPre.activeTimers.delete(tid);
        tobj.fn();
      }
    }
    await envPre.flushMicrotasks();

    assert.ok(postedBodies.length >= 1, 'pc=4955518168 pre-merge: must emit dirty-only POST');
    assert.equal(
      postedBodies[0].userLanguage,
      'ko',
      'pc=4955518168 pre-merge: first dirty-only POST MUST include userLanguage=ko',
    );
    assert.equal(
      postedBodies[0].subtitleEnabled,
      false,
      'pc=4955518168 pre-merge: first dirty-only POST MUST include subtitleEnabled=false',
    );
    assert.equal(
      Object.prototype.hasOwnProperty.call(postedBodies[0], 'proactiveChatEnabled'),
      false,
      'pc=4955518168 pre-merge: dirty-only POST must NOT leak untouched boot defaults like proactiveChatEnabled',
    );

    // Boot GET resolves late with stale rev 1 ('zh', true) -> dirty user intent MUST survive!
    resolveBootGet(makeJsonResponse(200, {
      success: true,
      revision: 1,
      settings: { subtitleEnabled: true, userLanguage: 'zh', proactiveChatEnabled: true },
    }, '"conversation-settings-1"'));
    await envPre.flushMicrotasks();
    assert.equal(envPre.win.appState.userLanguage, 'ko');
    assert.equal(envPre.win.appState.subtitleEnabled, false);
  }

  // (B) pc=4955564258: _handleIncomingSharedSettingsEvent MUST filter subtitle tokens outranked by
  // nekoSubtitleShared BEFORE _pendingSettingsKeys supersession, and preserve pending POST retry on
  // unconfirmed same-value peer snapshots while still cancelling retry on accepted different-value peer writes!
  {
    let failPosts = true;
    const postedBodies = [];
    const env = createFullSubtitleEnv((url, init) => {
      if (url.includes('/api/config/conversation-settings')) {
        if (!init.method || init.method === 'GET') {
          return Promise.resolve(makeJsonResponse(200, {
            success: true,
            revision: 1,
            settings: { subtitleEnabled: false, userLanguage: 'zh', proactiveChatEnabled: true, proactiveChatInterval: 30 },
          }, '"conversation-settings-1"'));
        }
        const parsed = JSON.parse(init.body || '{}');
        postedBodies.push(parsed);
        if (failPosts) {
          return Promise.resolve(makeJsonResponse(500, { success: false, error: 'db_down' }));
        }
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 2,
          settings: parsed,
        }, '"conversation-settings-2"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    });
    await env.flushMicrotasks();
    postedBodies.length = 0;
    env.activeTimers.clear();

    // Local user saves userLanguage='ja', POST fails 500 -> userLanguage pending, retry timer armed.
    env.win.appState.userLanguage = 'ja';
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 1);
    assert.equal(postedBodies[0].userLanguage, 'ja');
    const savedApp = JSON.parse(env.storage.get('project_neko_settings') || '{}');
    const appWid = savedApp._sharedWriteMeta.knownKeyWrites.userLanguage.writeId;
    const retryBefore = Array.from(env.activeTimers.entries()).filter(([, t]) => t.ms >= 1000);
    assert.equal(retryBefore.length, 1);
    const retryTimerId = retryBefore[0][0];

    // Raise nekoSubtitleShared's token floor for userLanguage='ja' to appWid + 200 (higher than app-settings' appWid).
    env.win.nekoSubtitleShared.updateSettings(
      { userLanguage: 'ja' },
      {
        source: 'app-settings-save',
        syncWriteTokens: { userLanguage: { writeId: appWid + 200, writerId: 'SUB-FLOOR-HIGH' } },
      },
    );

    // (B1) Late peer project_neko_settings snapshot carries userLanguage='en' at writeId=appWid+50
    // (outranks app-settings' appWid, BUT outranked by nekoSubtitleShared's appWid+200) ->
    // MUST be filtered out BEFORE _pendingSettingsKeys supersession! Retry timer MUST stay armed!
    env.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'en',
        subtitleEnabled: false,
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'PEER-STALE-SUB',
          writeId: appWid + 50,
          changedKeys: ['userLanguage'],
          knownKeyWrites: {
            userLanguage: { writeId: appWid + 50, writerId: 'PEER-STALE-SUB' },
          },
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(env.win.appState.userLanguage, 'ja', 'pc=4955564258: outranked peer snapshot must NOT change userLanguage');
    assert.equal(env.clearedTimers.has(retryTimerId), false, 'pc=4955564258: outranked peer snapshot must NOT cancel pending POST retry');
    assert.equal(env.activeTimers.has(retryTimerId), true);

    // (B2) Newer unconfirmed same-value peer snapshot (userLanguage='ja' @ appWid+400, no confirmedRevision) ->
    // MUST ALSO preserve pending POST retry!
    env.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'ja',
        subtitleEnabled: false,
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'PEER-SAME-UNCONFIRMED',
          writeId: appWid + 400,
          changedKeys: ['userLanguage'],
          knownKeyWrites: {
            userLanguage: { writeId: appWid + 400, writerId: 'PEER-SAME-UNCONFIRMED' },
          },
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(env.activeTimers.has(retryTimerId), true, 'pc=4955564258: unconfirmed same-value peer snapshot must preserve retry timer');

    // Recover server and fire preserved retry -> POSTs userLanguage='ja'!
    failPosts = false;
    const retryObj = env.activeTimers.get(retryTimerId);
    env.activeTimers.delete(retryTimerId);
    retryObj.fn();
    await env.flushMicrotasks();
    assert.equal(postedBodies.length, 2, 'pc=4955564258: preserved retry timer must re-POST userLanguage=ja');
    assert.equal(postedBodies[1].userLanguage, 'ja');

    // (B3) Control: accepted newer DIFFERENT-value peer snapshot (userLanguage='ko' @ writeId > current)
    // DOES adopt 'ko' and cancel failed POST retry!
    failPosts = true;
    env.activeTimers.clear();
    env.win.appState.userLanguage = 'en';
    env.win.saveNEKOSettings();
    await env.flushMicrotasks();
    const retryB3 = Array.from(env.activeTimers.entries()).filter(([, t]) => t.ms >= 1000);
    assert.equal(retryB3.length, 1);
    const retryB3Id = retryB3[0][0];

    const newestWid = Math.max(
      env.win.nekoSubtitleShared.getLatestWriteId(),
      JSON.parse(env.storage.get('project_neko_settings') || '{}')._sharedWriteMeta.writeId,
    ) + 500;
    env.win.dispatchEvent({
      type: 'storage',
      key: 'project_neko_settings',
      newValue: JSON.stringify({
        userLanguage: 'ko',
        subtitleEnabled: false,
        proactiveChatEnabled: true,
        _sharedWriteMeta: {
          writerId: 'PEER-SUPERSEDE',
          writeId: newestWid,
          changedKeys: ['userLanguage'],
          knownKeyWrites: {
            userLanguage: { writeId: newestWid, writerId: 'PEER-SUPERSEDE' },
          },
          hydrated: true,
          serverMerged: true,
        },
      }),
    });
    assert.equal(env.win.appState.userLanguage, 'ko', 'accepted different-value peer snapshot must adopt ko');
    assert.equal(env.clearedTimers.has(retryB3Id), true, 'accepted different-value peer snapshot must cancel pending POST retry');
  }

  // (C) Round 15b (#1093 Electron common.js:955/958/1177 regression guard):
  // Unchanged subtitleBridge.setSubtitleEnabled / setUserLanguage replays WITHOUT a preceding
  // subtitle-bus-sync baseline roll MUST NOT force-dirty keys, block in-flight boot GET hydration,
  // or leak into a subsequent unrelated saveSettings() changedKeys!
  {
    let resolveBootC = null;
    const postedC = [];
    const envC = createFullSubtitleEnv((url, init) => {
      if (url.includes('/api/config/conversation-settings') && (!init.method || init.method === 'GET')) {
        return new Promise((resolve) => { resolveBootC = resolve; });
      }
      if (url.includes('/api/config/conversation-settings') && init.method === 'POST') {
        const body = JSON.parse(init.body || '{}');
        postedC.push(body);
        return Promise.resolve(makeJsonResponse(200, {
          success: true,
          revision: 2,
          settings: Object.assign({ subtitleEnabled: true, userLanguage: 'ja', proactiveChatEnabled: true, proactiveChatInterval: 30 }, body),
        }, '"conversation-settings-2"'));
      }
      return Promise.resolve(makeJsonResponse(200, { success: true }));
    }, {
      initialAppState: { subtitleEnabled: false, userLanguage: 'zh' },
      initialStorage: [
        ['subtitleEnabled', 'false'],
        ['userLanguage', 'zh'],
      ],
    });
    await envC.flushMicrotasks();

    // Scenario 1: boot GET in flight (server has subtitleEnabled=true, userLanguage='ja');
    // Electron common.js replays unchanged defaults (false, 'zh') during an unrelated speakerVolume/proactive edit.
    envC.win.subtitleBridge.setSubtitleEnabled(false);
    envC.win.subtitleBridge.setUserLanguage('zh');
    const savedBeforeHydrate = JSON.parse(envC.storage.get('project_neko_settings') || '{}');
    const claimedBeforeHydrate = (savedBeforeHydrate._sharedWriteMeta && savedBeforeHydrate._sharedWriteMeta.changedKeys) || [];
    assert.equal(claimedBeforeHydrate.includes('subtitleEnabled'), false, 'unchanged setSubtitleEnabled replay must NOT claim subtitleEnabled dirty');
    assert.equal(claimedBeforeHydrate.includes('userLanguage'), false, 'unchanged setUserLanguage replay must NOT claim userLanguage dirty');

    // Boot GET completes with server truth { subtitleEnabled: true, userLanguage: 'ja' } -> MUST hydrate both!
    resolveBootC(makeJsonResponse(200, {
      success: true,
      revision: 1,
      settings: { subtitleEnabled: true, userLanguage: 'ja', proactiveChatEnabled: true, proactiveChatInterval: 30 },
    }, '"conversation-settings-1"'));
    await envC.flushMicrotasks();
    assert.equal(envC.win.appState.subtitleEnabled, true, 'boot GET must hydrate server subtitleEnabled=true');
    assert.equal(envC.win.appState.userLanguage, 'ja', 'boot GET must hydrate server userLanguage=ja');
    if (postedC.length > 0) {
      const lastPostC = postedC[postedC.length - 1];
      assert.equal(lastPostC.subtitleEnabled, true, 'no-op replays must NOT POST default subtitleEnabled=false over server truth');
      assert.equal(lastPostC.userLanguage, 'ja', 'no-op replays must NOT POST default userLanguage=zh over server truth');
    }

    // Scenario 3: standalone no-op setSubtitleEnabled(true) without calling saveSettings(), followed later
    // by an unrelated proactiveChatEnabled edit -> changedKeys must contain ONLY proactiveChatEnabled!
    envC.win.subtitleBridge.setSubtitleEnabled(true);
    envC.win.proactiveChatEnabled = false;
    envC.win.appState.proactiveChatEnabled = false;
    envC.win.saveNEKOSettings();
    await envC.flushMicrotasks();
    const savedAfterUnrelated = JSON.parse(envC.storage.get('project_neko_settings') || '{}');
    const claimedAfterUnrelated = (savedAfterUnrelated._sharedWriteMeta && savedAfterUnrelated._sharedWriteMeta.changedKeys) || [];
    assert.deepEqual(claimedAfterUnrelated, ['proactiveChatEnabled'], 'no-op setSubtitleEnabled must NOT leak into subsequent unrelated save changedKeys');
  }
});
