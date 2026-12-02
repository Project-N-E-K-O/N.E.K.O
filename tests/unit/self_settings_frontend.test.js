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
