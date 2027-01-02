'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

/**
 * Targeted behavioral tests for Track 1B-A3a:
 * 1. Incremental NekoChatWindow.createStore / mountWithStore host bridge
 *    (bypassing ingestLegacyProps and full-list scans on append/patch/remove/slice updates).
 * 2. Smooth fallback to legacy NekoChatWindow.mount() / mountChatWindow().
 * 3. Deep-frozen ReadonlyChatMessage isolation between store snapshots and host I.state.messages.
 * 4. Preservation of yui-guide-* undefined turnId and baseAvatarUrl contracts.
 * 5. Replacement of 100ms _assistantReplyQueue setInterval polling with
 *    AssistantTurnPipeline.whenDrained() (normal drain, cancel on reset, timeout,
 *    and safe fallback without AssistantTurnPipeline).
 */

const { readWebSocketSource } = require('../support/websocket-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const { readMigratedPartSource, chatHostContext, runMigratedPartInContext, transpileTsSource } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
const GEOMETRY_PATH = 'static/app/app-react-chat-window/geometry-and-messages.js';
const ACTIONS_PATH = 'static/app/app-react-chat-window/message-bundle-actions-and-prompts.js';
const RESIZE_PATH = path.join(ROOT, 'static/app/app-react-chat-window/resize-drag-and-api.js');
const TEXT_UTILS_PATH = path.join(ROOT, 'static/app/app-chat-text-utils.js');
const ADAPTER_PATH = path.join(ROOT, 'static/app/app-chat-adapter.js');

const ACTIONS_SRC = readMigratedPartSource(ACTIONS_PATH, { repoRoot: ROOT });
const RESIZE_SRC = readMigratedPartSource(RESIZE_PATH);
const TEXT_UTILS_SRC = flatDomainScript(TEXT_UTILS_PATH);
const ADAPTER_SRC = flatDomainScript(ADAPTER_PATH);

// Sliced listeners still call the host's real late-binding checks.
function runHostListener(source, globals) {
  const context = vm.createContext(globals);
  const { requireBinding, requireHostFields } = runMigratedPartInContext('frontend/app-shell/src/chat-host/context.ts', context);
  Object.assign(context, { requireBinding, requireHostFields });
  return vm.runInContext(source, context);
}

function deepCloneAndFreeze(value, seen = new WeakMap()) {
  if (value === null || typeof value !== 'object') return value;
  if (seen.has(value)) return seen.get(value);
  if (Array.isArray(value)) {
    const out = value.map((item) => deepCloneAndFreeze(item, seen));
    seen.set(value, out);
    return Object.freeze(out);
  }
  const out = {};
  seen.set(value, out);
  for (const key of Object.keys(value)) {
    out[key] = deepCloneAndFreeze(value[key], seen);
  }
  return Object.freeze(out);
}

function deepEqualData(a, b) {
  if (Object.is(a, b)) return true;
  if (a === null || b === null || typeof a !== 'object' || typeof b !== 'object') return false;
  if (Array.isArray(a)) {
    if (!Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i += 1) {
      if (!deepEqualData(a[i], b[i])) return false;
    }
    return true;
  }
  if (Array.isArray(b)) return false;
  const keysA = Object.keys(a);
  const keysB = Object.keys(b);
  if (keysA.length !== keysB.length) return false;
  for (let i = 0; i < keysA.length; i += 1) {
    const key = keysA[i];
    if (!Object.prototype.hasOwnProperty.call(b, key)) return false;
    if (!deepEqualData(a[key], b[key])) return false;
  }
  return true;
}

/**
 * Instrumented ChatStore faithful to #4918 chat-store.ts semantics:
 * - Deeply freezes every stored message (without freezing caller input).
 * - Preserves optional turnId without fabricating one.
 * - Tracks errorResetSeq identically to chat-store.ts (bumps only on real slice
 *   changes for incremental methods, and unconditionally on ingestLegacyProps).
 * - Counts every slice & legacy-bridge call so tests can assert O(1) incremental paths.
 */
function createInstrumentedChatStore(options = {}) {
  const counts = {
    appendMessage: 0,
    patchMessage: 0,
    removeMessages: 0,
    replaceMessages: 0,
    setCaption: 0,
    setTurnLifecycle: 0,
    patchSurface: 0,
    patchComposer: 0,
    patchExtensions: 0,
    patchChrome: 0,
    setHandlers: 0,
    ingestLegacyProps: 0,
    dispose: 0,
  };
  const calls = [];
  let disposed = false;
  let errorResetSeq = 0;
  let snapshot = Object.freeze({
    messages: Object.freeze([]),
    caption: null,
    turnLifecycle: null,
    surface: Object.freeze({}),
    composer: Object.freeze({}),
    extensions: Object.freeze({ avatarToolRequests: Object.freeze({}) }),
    chrome: Object.freeze({}),
    handlers: Object.freeze({}),
  });

  function stripHostOnlyFields(raw) {
    if (!raw || typeof raw !== 'object' || !raw.id) return null;
    if (typeof options.validateMessage === 'function' && !options.validateMessage(raw)) {
      return null;
    }
    const copy = {};
    for (const key of Object.keys(raw)) {
      if (key === 'baseAvatarUrl') continue;
      if (raw[key] !== undefined) copy[key] = raw[key];
    }
    return deepCloneAndFreeze(copy);
  }

  function commitSlice(key, nextValue, forceErrorReset = false) {
    const changed = key ? !deepEqualData(snapshot[key], nextValue) : false;
    if (changed) {
      snapshot = Object.freeze({ ...snapshot, [key]: nextValue });
    }
    if (forceErrorReset || changed) {
      errorResetSeq += 1;
    }
    return changed;
  }

  function mergeCleanSlice(prev, patch) {
    const out = { ...prev };
    for (const key of Object.keys(patch || {})) {
      if (patch[key] === undefined) {
        delete out[key];
      } else {
        out[key] = patch[key];
      }
    }
    return Object.freeze(out);
  }

  const store = {
    counts,
    calls,
    isDisposed() {
      return disposed;
    },
    getSnapshot() {
      return snapshot;
    },
    subscribeSlice() {
      return () => {};
    },
    getErrorResetSeq() {
      return errorResetSeq;
    },
    subscribeErrorReset() {
      return () => {};
    },
    appendMessage(raw) {
      counts.appendMessage += 1;
      calls.push({ op: 'appendMessage', id: raw && raw.id });
      const validated = stripHostOnlyFields(raw);
      if (!validated) return null;
      commitSlice('messages', Object.freeze([...snapshot.messages, validated]));
      return validated;
    },
    patchMessage(id, patch) {
      counts.patchMessage += 1;
      calls.push({ op: 'patchMessage', id });
      if (options.forcePatchMessageNull && options.forcePatchMessageNull(id, patch)) {
        return null;
      }
      const idx = snapshot.messages.findIndex((m) => m.id === id);
      if (idx < 0) return null;
      const merged = { ...snapshot.messages[idx], ...patch, id: snapshot.messages[idx].id };
      const validated = stripHostOnlyFields(merged);
      if (!validated) return null;
      if (deepEqualData(snapshot.messages[idx], validated)) {
        return snapshot.messages[idx];
      }
      const next = snapshot.messages.slice();
      next[idx] = validated;
      commitSlice('messages', Object.freeze(next));
      return validated;
    },
    removeMessages(ids) {
      counts.removeMessages += 1;
      calls.push({ op: 'removeMessages', ids: ids.slice() });
      const idSet = new Set(ids);
      const next = snapshot.messages.filter((m) => !idSet.has(m.id));
      if (next.length !== snapshot.messages.length) {
        commitSlice('messages', Object.freeze(next));
      }
    },
    replaceMessages(rawList) {
      counts.replaceMessages += 1;
      calls.push({ op: 'replaceMessages', length: Array.isArray(rawList) ? rawList.length : -1 });
      const next = [];
      for (const item of rawList || []) {
        const validated = stripHostOnlyFields(item);
        if (validated) next.push(validated);
      }
      commitSlice('messages', Object.freeze(next));
    },
    setCaption(caption) {
      counts.setCaption += 1;
      calls.push({ op: 'setCaption', turnId: caption ? caption.turnId : null });
      const next = caption ? deepCloneAndFreeze(caption) : null;
      commitSlice('caption', next);
    },
    setTurnLifecycle(lifecycle) {
      counts.setTurnLifecycle += 1;
      calls.push({ op: 'setTurnLifecycle', turnId: lifecycle ? lifecycle.turnId : null });
      const next = lifecycle ? deepCloneAndFreeze(lifecycle) : null;
      commitSlice('turnLifecycle', next);
    },
    patchSurface(patch) {
      counts.patchSurface += 1;
      calls.push({ op: 'patchSurface' });
      commitSlice('surface', mergeCleanSlice(snapshot.surface, patch));
    },
    patchComposer(patch) {
      counts.patchComposer += 1;
      calls.push({ op: 'patchComposer' });
      commitSlice('composer', mergeCleanSlice(snapshot.composer, patch));
    },
    patchExtensions(patch) {
      counts.patchExtensions += 1;
      calls.push({ op: 'patchExtensions' });
      const nextReqs = patch && patch.avatarToolRequests
        ? mergeCleanSlice(snapshot.extensions.avatarToolRequests, patch.avatarToolRequests)
        : snapshot.extensions.avatarToolRequests;
      const mergedExt = mergeCleanSlice(snapshot.extensions, patch);
      commitSlice(
        'extensions',
        Object.freeze({ ...mergedExt, avatarToolRequests: nextReqs }),
      );
    },
    patchChrome(patch) {
      counts.patchChrome += 1;
      calls.push({ op: 'patchChrome' });
      commitSlice('chrome', mergeCleanSlice(snapshot.chrome, patch));
    },
    setHandlers(patch) {
      counts.setHandlers += 1;
      calls.push({ op: 'setHandlers' });
      commitSlice('handlers', mergeCleanSlice(snapshot.handlers, patch));
    },
    ingestLegacyProps(rawProps) {
      counts.ingestLegacyProps += 1;
      calls.push({ op: 'ingestLegacyProps' });
      const src = rawProps && typeof rawProps === 'object' ? rawProps : {};
      const pick = (keys) => {
        const out = {};
        for (const k of keys) {
          if (src[k] !== undefined) out[k] = src[k];
        }
        return Object.freeze(out);
      };
      const nextSurface = pick([
        'chatSurfaceMode', 'compactChatState', 'compactMinimizeCancelSeq',
        'compactUnfoldFrom', 'compactInputLocked', 'catLocalTextOnly',
      ]);
      const nextComposer = pick([
        'composerHidden', 'goodbyeComposerHidden', 'composerDisabled',
        'composerAttachments', 'inputPlaceholder', 'inputHint',
        'audioMessageTarget', 'rollbackDraft', '_rollbackKey', '_avatarToolDeactivationKey',
      ]);
      const nextReqs = pick([
        'avatarToolMenuOpenRequest', 'compactToolDrawerOpenRequest', 'compactToolFanOpenRequest',
        'compactHistoryOpenRequest',
      ]);
      const nextExtTop = pick([
        'translateEnabled', 'galgameModeEnabled', 'galgameOptions',
        'galgameOptionsLoading', 'choicePrompt', 'theaterPresentation', 'visitBar',
      ]);
      const nextExtensions = Object.freeze({ ...nextExtTop, avatarToolRequests: nextReqs });
      const nextChrome = pick([
        'title', 'iconSrc', 'userName', 'assistantName', 'sendButtonLabel',
        'chatWindowAriaLabel', 'messageListAriaLabel', 'composerToolsAriaLabel',
        'composerAttachmentsAriaLabel', 'importImageButtonLabel', 'screenshotButtonLabel',
        'importImageButtonAriaLabel', 'screenshotButtonAriaLabel', 'removeAttachmentButtonAriaLabel',
        'failedStatusLabel', 'jukeboxButtonLabel', 'jukeboxButtonAriaLabel',
        'avatarGeneratorButtonLabel', 'avatarGeneratorButtonAriaLabel',
        'exportConversationButtonLabel', 'exportConversationButtonAriaLabel',
        'translateButtonLabel', 'translateButtonAriaLabel',
        'galgameToggleButtonLabel', 'galgameToggleButtonAriaLabel', 'galgameLoadingLabel',
      ]);
      const nextHandlers = pick([
        'onComposerAudioMessage', 'onAudioMessageActiveChange', 'onNekoPowerAskWaitingChange',
        'onMinimizedChatMessageChange', 'onCompactChatStateChange', 'onCompactMinimizeRequest',
        'onCompactUnfoldPainted', 'onMessageAction', 'onComposerImportImage',
        'onComposerScreenshot', 'onComposerRemoveAttachment', 'onComposerSubmit',
        'onAvatarInteraction', 'onAvatarToolStateChange', 'onJukeboxClick',
        'onAvatarGeneratorClick', 'onExportConversationClick', 'onTranslateToggle',
        'onGalgameModeToggle', 'onGalgameOptionSelect', 'onTheaterSubmit',
        'onTheaterSuggestedInputSelect', 'onTheaterEnd', 'onVisitBarAction',
        'onChoiceSelect', 'onOpenPowerDetail', 'onMiniGameLaunch',
        'onWatchTogetherLaunch', 'onStickerOptimisticUpdate',
        'onStickerOptimisticDiscard', 'onStickerBatchSubmit',
      ]);
      const nextMessages = [];
      if (Array.isArray(src.messages)) {
        for (const item of src.messages) {
          const validated = stripHostOnlyFields(item);
          if (validated) nextMessages.push(validated);
        }
      }
      const nextSnapshot = {
        ...snapshot,
        messages: deepEqualData(snapshot.messages, nextMessages) ? snapshot.messages : Object.freeze(nextMessages),
        surface: deepEqualData(snapshot.surface, nextSurface) ? snapshot.surface : nextSurface,
        composer: deepEqualData(snapshot.composer, nextComposer) ? snapshot.composer : nextComposer,
        extensions: deepEqualData(snapshot.extensions, nextExtensions) ? snapshot.extensions : nextExtensions,
        chrome: deepEqualData(snapshot.chrome, nextChrome) ? snapshot.chrome : nextChrome,
        handlers: deepEqualData(snapshot.handlers, nextHandlers) ? snapshot.handlers : nextHandlers,
      };
      const anyChanged = nextSnapshot.messages !== snapshot.messages
        || nextSnapshot.surface !== snapshot.surface
        || nextSnapshot.composer !== snapshot.composer
        || nextSnapshot.extensions !== snapshot.extensions
        || nextSnapshot.chrome !== snapshot.chrome
        || nextSnapshot.handlers !== snapshot.handlers;
      if (anyChanged) {
        snapshot = Object.freeze(nextSnapshot);
      }
      errorResetSeq += 1;
    },
    dispose() {
      counts.dispose += 1;
      disposed = true;
    },
  };

  return store;
}

function createHostHarness(options = {}) {
  const {
    storeMode = 'store', // 'store' | 'legacy-mount' | 'legacy-mountChatWindow' | 'invalid-store' | 'none'
    overlayHidden = false,
    withAdapter = false,
    storeOptions = {},
    fetchImpl = null,
  } = options;

  const listeners = new Map();
  const events = [];
  const timeouts = new Map();
  let nextTimeoutId = 1;
  let setIntervalCalls = 0;
  let clearIntervalCalls = 0;

  const mountCalls = [];
  const mountWithStoreCalls = [];
  const createdStores = [];
  const audioLeaseSyncs = [];
  let catLocalActive = false;
  let catLocalDisplayMessages = [];

  const rootEl = {
    id: 'react-chat-window-root',
    querySelector: () => null,
    contains: () => false,
  };
  const overlayEl = {
    id: 'react-chat-window-overlay',
    hidden: overlayHidden,
  };
  const shellEl = {
    id: 'react-chat-window-shell',
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {},
    removeAttribute() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 420, height: 320 }),
  };

  const domById = new Map([
    ['react-chat-window-root', rootEl],
    ['react-chat-window-overlay', overlayEl],
    ['react-chat-window-shell', shellEl],
  ]);

  const storage = new Map();
  const localStorageObj = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => { storage.set(k, String(v)); },
    removeItem: (k) => { storage.delete(k); },
    get length() { return storage.size; },
    key: (i) => Array.from(storage.keys())[i] || null,
  };

  const I = {
    BUNDLE_SRC: '/static/react/neko-chat/neko-chat-window.iife.js',
    EVENT_PREFIX: 'react-chat-window:',
    GALGAME_HISTORY_LIMIT: 6,
    loadedPromise: null,
    mounted: false,
    _sortKeySeq: 0,
    tutorialChatRequestSeq: 0,
    compactUnfoldFrom: null,
    lastRestorableChatSurfaceMode: 'compact',
    state: {
      viewProps: null,
      messages: [],
      composerAttachments: [],
      composerHidden: false,
      goodbyeComposerHidden: false,
      homeTutorialInteractionLocked: false,
      homeTutorialInputLocked: false,
      galgameModeEnabled: false,
      galgameOptions: [],
      galgameOptionsLoading: false,
      galgameTemporarilyDisabled: false,
      _galgameRequestSeq: 0,
      choicePrompt: null,
      _launchedMiniGameSessionIds: Object.create(null),
      pendingIcebreakerGalgameHandoffMessageId: '',
      pendingRollbackDrafts: Object.create(null),
      rollbackDraft: '',
      _rollbackKey: '',
      _avatarToolDeactivationKey: '',
      pendingAvatarInteractions: [],
      chatSurfaceMode: 'compact',
      compactChatState: 'default',
      audioMessageActive: false,
      audioMessagePhase: 'idle',
      audioMessageTarget: '',
      deferredAudioMessageTarget: null,
      onComposerAudioMessage: null,
      onTheaterSubmit: null,
      onTheaterSuggestedInputSelect: null,
    },
    shellStateMachine: {
      syncAudioMessageLease(active, phase) {
        audioLeaseSyncs.push({ active, phase });
      },
    },
    $: (id) => domById.get(id) || null,
    isMobileWidth: () => false,
    getCurrentChatSurfaceMode: () => I.state.chatSurfaceMode,
    getCurrentCompactChatState: () => I.state.compactChatState,
    normalizeCompactChatState: (s) => (s === 'input' || s === 'options' ? s : 'default'),
    coerceChatSurfaceModeForHost: (m) => (m === 'full' || m === 'minimized' ? m : 'compact'),
    resetCompactChatState: () => { I.state.compactChatState = 'default'; },
    setCompactChatState: (s) => { I.state.compactChatState = s; },
    persistChatSurfaceModePreference: () => {},
    syncChatSurfaceModeUI: () => {},
    seedCompactSurfaceAnchorForRender: () => {},
    getEffectiveComposerHidden: () => !!(I.state.composerHidden || I.state.goodbyeComposerHidden),
    getEffectiveComposerAttachmentsVisible: () => !I.getEffectiveComposerHidden() && I.state.composerAttachments.length > 0,
    syncComposerAttachmentsVisibility: () => {},
    applyGalgameBodyClass: () => {},
    persistGalgameModePreference: () => {},
    readGalgameModePreference: () => false,
    getEffectiveGalgameEnabled: () => !!I.state.galgameModeEnabled && !I.getEffectiveComposerHidden(),
    isCatLocalChatActive: () => catLocalActive,
    getCatLocalChatDisplayMessages: () => catLocalDisplayMessages,
    isVisitChatActive: () => false,
    getVisitChatView: () => null,
    shouldDelayCompactSurfaceOpenForModel: () => false,
    isCompactHomeMinimizeBallEnabled: () => false,
    isHomeCompactMinimizeBallRoute: () => false,
    dispatchCompactSurfaceLayoutChange: () => {},
    syncCompactSurfaceAnchor: () => {},
    scheduleCompactMinimizeBallTracking: () => {},
    restoreHomeTutorialCompactChatState: () => {},
  };

  function makeNekoChatWindowApi(mode) {
    if (mode === 'none') return undefined;
    if (mode === 'legacy-mount') {
      return {
        mount(root, props) {
          mountCalls.push({ root, props });
        },
        unmount() {},
      };
    }
    if (mode === 'legacy-mountChatWindow') {
      return {
        mountChatWindow(root, props) {
          mountCalls.push({ root, props });
        },
      };
    }
    if (mode === 'invalid-store') {
      return {
        createStore() {
          return { invalid: true, dispose() {} };
        },
        mountWithStore(root, store) {
          mountWithStoreCalls.push({ root, store });
        },
        mount(root, props) {
          mountCalls.push({ root, props });
        },
      };
    }
    return {
      createStore(initialProps) {
        const store = createInstrumentedChatStore(storeOptions);
        if (initialProps !== undefined) {
          store.ingestLegacyProps(initialProps);
        }
        createdStores.push(store);
        return store;
      },
      mountWithStore(root, store) {
        mountWithStoreCalls.push({ root, store });
      },
      mount(root, props) {
        mountCalls.push({ root, props });
      },
      unmount() {},
    };
  }

  class FakeEvent {
    constructor(type) {
      this.type = type;
    }
  }

  class FakeCustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  }

  const bodyClassList = { add() {}, remove() {}, contains: () => false };
  const docElStyle = { setProperty() {}, removeProperty() {} };
  const documentObj = {
    readyState: 'complete',
    body: {
      classList: bodyClassList,
      appendChild() {},
      matches: () => false,
    },
    documentElement: {
      style: docElStyle,
      dataset: {},
    },
    getElementById: (id) => domById.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => ({
      tagName: String(tag).toUpperCase(),
      dataset: {},
      style: {},
      classList: { add() {}, remove() {}, contains: () => false },
      addEventListener() {},
      removeEventListener() {},
      setAttribute() {},
      getAttribute: () => null,
      appendChild() {},
    }),
    addEventListener() {},
    removeEventListener() {},
  };

  function fakeSetTimeout(fn, delay) {
    const id = nextTimeoutId++;
    timeouts.set(id, { fn, delay: Number(delay) || 0 });
    return id;
  }
  function fakeClearTimeout(id) {
    timeouts.delete(id);
  }
  function fakeSetInterval() {
    setIntervalCalls += 1;
    return 9999;
  }
  function fakeClearInterval() {
    clearIntervalCalls += 1;
  }

  const windowObj = {
    reactChatWindowHost: {},
    NekoChatWindow: makeNekoChatWindowApi(storeMode),
    appState: { lanlan_name: 'Neko' },
    lanlan_config: { lanlan_name: 'Neko' },
    master_display_name: 'Alice',
    location: { pathname: '/', search: '', origin: 'http://127.0.0.1:48911' },
    innerWidth: 1280,
    innerHeight: 720,
    localStorage: localStorageObj,
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    setInterval: fakeSetInterval,
    clearInterval: fakeClearInterval,
    requestAnimationFrame: () => 0,
    cancelAnimationFrame: () => {},
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(ev) {
      events.push(ev);
      const list = (listeners.get(ev.type) || []).slice();
      for (const fn of list) fn(ev);
      return true;
    },
    getCurrentTimeString: () => '12:00:00',
    fetch: fetchImpl || (async () => ({ ok: true, json: async () => ({ options: [] }) })),
  };
  windowObj.window = windowObj;
  windowObj.document = documentObj;

  const ctx = vm.createContext({
    window: windowObj,
    self: windowObj,
    document: documentObj,
    localStorage: localStorageObj,
    fetch: windowObj.fetch,
    console: { log() {}, info() {}, debug() {}, warn() {}, error() {} },
    Event: FakeEvent,
    CustomEvent: FakeCustomEvent,
    URLSearchParams,
    AbortController,
    Promise,
    Map,
    Set,
    WeakMap,
    Date,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    JSON,
    Error,
    RegExp,
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    setInterval: fakeSetInterval,
    clearInterval: fakeClearInterval,
  });
  ctx.globalThis = ctx;

  chatHostContext(ctx, I);
  runMigratedPartInContext(GEOMETRY_PATH, ctx, { repoRoot: ROOT }).initGeometryAndMessages();
  runMigratedPartInContext(ACTIONS_PATH, ctx, { repoRoot: ROOT }).initMessageBundleActionsAndPrompts();
  if (options.withDock) {
    runMigratedPartInContext('static/app/app-react-chat-window/minimize-and-idle-dock.js', ctx, { repoRoot: ROOT })
      .initMinimizeAndIdleDock();
  }

  // Bind public host methods the same way resize-drag-and-api.js does so tests can call either I.* or host.*.
  Object.assign(windowObj.reactChatWindowHost, {
    ensureBundleLoaded: I.ensureBundleLoaded,
    setViewProps: I.setViewProps,
    setMessages: I.setMessages,
    setComposerAttachments: I.setComposerAttachments,
    setComposerHidden: I.setComposerHidden,
    setGoodbyeComposerHidden: I.setGoodbyeComposerHidden,
    setGalgameModeEnabled: I.setGalgameModeEnabled,
    setTranslateEnabled: I.setTranslateEnabled,
    setMiniGameInvitePrompt: I.setMiniGameInvitePrompt,
    setCompactHistoryOpen: I.setCompactHistoryOpen,
    setCompactCaption: I.setCompactCaption,
    getCompactCaption: I.getCompactCaption,
    setTurnLifecycle: I.setTurnLifecycle,
    deactivateAvatarTool: I.deactivateAvatarTool,
    rollbackLastDraft: I.rollbackLastDraft,
    appendMessage: I.appendMessage,
    updateMessage: I.updateMessage,
    removeMessage: I.removeMessage,
    clearGuideMessages: I.clearGuideMessages,
    clearMessages: I.clearMessages,
    captureSwitchSnapshot: I.captureSwitchSnapshot,
    restoreSwitchSnapshot: I.restoreSwitchSnapshot,
    getState: I.getStateSnapshot,
  });

  if (withAdapter) {
    vm.runInContext(TEXT_UTILS_SRC, ctx, { filename: 'app-chat-text-utils.js', timeout: 5000 });
    vm.runInContext(ADAPTER_SRC, ctx, { filename: 'app-chat-adapter.js', timeout: 5000 });
  }

  return {
    I,
    host: windowObj.reactChatWindowHost,
    window: windowObj,
    rootEl,
    overlayEl,
    domById,
    events,
    listeners,
    timeouts,
    mountCalls,
    mountWithStoreCalls,
    createdStores,
    audioLeaseSyncs,
    makeNekoChatWindowApi,
    get setIntervalCalls() { return setIntervalCalls; },
    get clearIntervalCalls() { return clearIntervalCalls; },
    setCatLocal(active, msgs = []) {
      catLocalActive = active;
      catLocalDisplayMessages = msgs;
    },
    fireAllTimeouts() {
      const entries = Array.from(timeouts.entries());
      timeouts.clear();
      for (const [, entry] of entries) {
        entry.fn();
      }
    },
  };
}

async function flushMicrotasks() {
  for (let i = 0; i < 12; i += 1) {
    await Promise.resolve();
  }
}

test('createStore + mountWithStore mounts once and routes appendMessage/updateMessage/removeMessage incrementally without ingestLegacyProps', () => {
  const h = createHostHarness({ storeMode: 'store' });

  assert.equal(h.I.mountWindow(), true);
  assert.equal(h.createdStores.length, 1);
  assert.equal(h.mountWithStoreCalls.length, 1);
  assert.equal(h.mountWithStoreCalls[0].root, h.rootEl);
  assert.equal(h.mountCalls.length, 0, 'legacy mount() must not be called when createStore+mountWithStore exist');

  const store = h.createdStores[0];
  assert.equal(store.counts.ingestLegacyProps, 0, 'ingestLegacyProps must never be called on store path');
  assert.equal(store.counts.replaceMessages, 1, 'initial mount populates messages once');

  // Hot path #1: append 15 messages incrementally.
  const surfaceBefore = store.counts.patchSurface;
  const composerBefore = store.counts.patchComposer;
  const chromeBefore = store.counts.patchChrome;
  const handlersBefore = store.counts.setHandlers;
  for (let i = 1; i <= 15; i += 1) {
    h.host.appendMessage({
      id: `msg-${i}`,
      role: 'assistant',
      blocks: [{ type: 'text', text: `line ${i}` }],
      status: 'streaming',
    });
  }
  assert.equal(store.counts.appendMessage, 15, 'every append should hit incremental store.appendMessage');
  assert.equal(store.counts.replaceMessages, 1, 'incremental appends must bypass store.replaceMessages');
  assert.equal(store.counts.ingestLegacyProps, 0, 'incremental appends must bypass store.ingestLegacyProps');
  assert.equal(store.counts.patchSurface, surfaceBefore);
  assert.equal(store.counts.patchComposer, composerBefore);
  assert.equal(store.counts.patchChrome, chromeBefore);
  assert.equal(store.counts.setHandlers, handlersBefore);
  assert.equal(store.getSnapshot().messages.length, 15);

  // Hot path #2: stream 20 chunks via updateMessage.
  for (let chunk = 1; chunk <= 20; chunk += 1) {
    h.host.updateMessage('msg-15', {
      blocks: [{ type: 'text', text: `line 15 chunk ${chunk}` }],
      status: chunk < 20 ? 'streaming' : 'sent',
    });
  }
  assert.equal(store.counts.patchMessage, 20, 'every streaming chunk should hit incremental store.patchMessage');
  assert.equal(store.counts.replaceMessages, 1, 'streaming updateMessage must bypass store.replaceMessages');
  assert.equal(store.counts.ingestLegacyProps, 0, 'streaming updateMessage must bypass store.ingestLegacyProps');
  assert.equal(store.getSnapshot().messages[14].blocks[0].text, 'line 15 chunk 20');
  assert.equal(store.getSnapshot().messages[14].status, 'sent');

  // Hot path #3: removeMessage & clearGuideMessages hit store.removeMessages incrementally.
  h.host.appendMessage({
    id: 'yui-guide-intro',
    role: 'assistant',
    blocks: [{ type: 'text', text: 'guide line' }],
  });
  assert.equal(store.counts.appendMessage, 16);
  assert.equal(h.host.clearGuideMessages(), true);
  assert.equal(store.counts.removeMessages, 1);
  assert.equal(store.counts.replaceMessages, 1);
  assert.equal(store.getSnapshot().messages.some((m) => m.id === 'yui-guide-intro'), false);

  assert.equal(h.host.removeMessage('msg-1'), true);
  assert.equal(store.counts.removeMessages, 2);
  assert.equal(store.counts.replaceMessages, 1);
  assert.equal(store.counts.ingestLegacyProps, 0);
  assert.equal(store.getSnapshot().messages.length, 14);
});

test('50-message MAX_MESSAGES eviction stays incremental; out-of-order sortKey, patchMessage null, and catLocal messages reconcile via replaceMessages', () => {
  let forcePatchNull = false;
  const h = createHostHarness({
    storeMode: 'store',
    storeOptions: {
      forcePatchMessageNull: () => forcePatchNull,
    },
  });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  // Fill to 50 messages with monotonic sortKeys.
  for (let i = 1; i <= 50; i += 1) {
    h.host.appendMessage({
      id: `m-${i}`,
      role: 'assistant',
      sortKey: i * 10,
      blocks: [{ type: 'text', text: `msg ${i}` }],
    });
  }
  assert.equal(store.counts.appendMessage, 50);
  assert.equal(store.counts.removeMessages, 0);
  assert.equal(store.counts.replaceMessages, 1);

  // Message #51 evicts m-1 incrementally (removeMessages + appendMessage, still 0 replaceMessages).
  h.host.appendMessage({
    id: 'm-51',
    role: 'assistant',
    sortKey: 510,
    blocks: [{ type: 'text', text: 'msg 51' }],
  });
  assert.equal(store.counts.removeMessages, 1);
  assert.equal(store.counts.appendMessage, 51);
  assert.equal(store.counts.replaceMessages, 1);
  assert.equal(store.getSnapshot().messages.length, 50);
  assert.equal(store.getSnapshot().messages[0].id, 'm-2');
  assert.equal(store.getSnapshot().messages[49].id, 'm-51');

  // Out-of-order append falls back cleanly to replaceMessages to preserve sorted order.
  h.host.appendMessage({
    id: 'm-early',
    role: 'assistant',
    sortKey: 25,
    blocks: [{ type: 'text', text: 'inserted early' }],
  });
  assert.equal(store.counts.replaceMessages, 2);
  assert.equal(store.getSnapshot().messages[0].id, 'm-early');

  // updateMessage that reorders sortKey falls back to replaceMessages.
  h.host.updateMessage('m-51', { sortKey: 22 });
  assert.equal(store.counts.replaceMessages, 3);
  assert.equal(store.getSnapshot().messages[0].id, 'm-51');

  // patchMessage returning null reconciles via replaceMessages so store never holds stale state.
  forcePatchNull = true;
  h.host.updateMessage('m-51', { blocks: [{ type: 'text', text: 'reconciled text' }] });
  forcePatchNull = false;
  assert.equal(store.counts.replaceMessages, 4);
  assert.equal(store.getSnapshot().messages[0].blocks[0].text, 'reconciled text');

  // Cat-local messages enter and exit cleanly via general renderWindow().
  const catMsg = h.I.normalizeMessage({
    id: 'cat-local-1',
    role: 'assistant',
    blocks: [{ type: 'text', text: 'meow~' }],
  }, 9999);
  h.setCatLocal(true, [catMsg]);
  h.I.renderWindow();
  assert.equal(store.counts.replaceMessages, 5);
  assert.equal(store.getSnapshot().messages[store.getSnapshot().messages.length - 1].id, 'cat-local-1');

  h.setCatLocal(false, []);
  h.I.renderWindow();
  assert.equal(store.counts.replaceMessages, 6);
  assert.equal(store.getSnapshot().messages.some((m) => m.id === 'cat-local-1'), false);
  assert.equal(store.counts.ingestLegacyProps, 0);
});

test('host I.state.messages stays isolated from deeply frozen store ReadonlyChatMessage snapshots', () => {
  const h = createHostHarness({ storeMode: 'store' });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  const appended = h.host.appendMessage({
    id: 'iso-1',
    role: 'assistant',
    avatarUrl: 'data:image/png;base64,BASE',
    blocks: [{ type: 'text', text: 'hello' }],
  });

  const storeMsg = store.getSnapshot().messages[0];
  assert.equal(Object.isFrozen(storeMsg), true, 'store snapshot message must be frozen');
  assert.equal(Object.isFrozen(storeMsg.blocks), true, 'store snapshot blocks must be deeply frozen');
  assert.equal(Object.isFrozen(h.I.state.messages[0]), false, 'host I.state.messages entry must stay mutable and isolated');
  assert.notStrictEqual(h.I.state.messages[0], storeMsg);
  assert.strictEqual(h.I.state.messages[0], appended);

  // Mutating host-owned copy or getState() clone never touches frozen store snapshot.
  const hostClone = h.host.getState().messages[0];
  hostClone.blocks[0].text = 'mutated-clone';
  assert.equal(store.getSnapshot().messages[0].blocks[0].text, 'hello');

  // Feeding deeply frozen store messages back into host APIs never throws in strict mode.
  assert.doesNotThrow(() => {
    h.host.appendMessage(storeMsg);
    h.host.updateMessage('iso-1', Object.freeze({ blocks: Object.freeze([Object.freeze({ type: 'text', text: 'patched' })]) }));
    h.host.setMessages([storeMsg]);
    h.window.appChatAvatar = { getCurrentAvatarDataUrl: () => 'data:image/png;base64,CUSTOM' };
    h.I.refreshAssistantAvatarUrls();
  });
  assert.equal(store.counts.ingestLegacyProps, 0);
  assert.doesNotThrow(() => {
    h.host.restoreSwitchSnapshot({ messages: [storeMsg] });
  });
  assert.equal(store.getSnapshot().messages.length, 1);
});

test('yui-guide-* direct host.appendMessage / updateMessage never fabricates turnId in host or store', () => {
  const h = createHostHarness({ storeMode: 'store' });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  h.host.appendMessage({
    id: 'yui-guide-step-1',
    role: 'assistant',
    blocks: [{ type: 'text', text: 'Look over here!' }],
    status: 'streaming',
  });
  assert.equal(h.I.state.messages[0].turnId, undefined);
  assert.equal(store.getSnapshot().messages[0].turnId, undefined);

  h.host.updateMessage('yui-guide-step-1', {
    blocks: [{ type: 'text', text: 'Look over here! Ready?' }],
    status: 'sent',
  });
  assert.equal(h.I.state.messages[0].turnId, undefined);
  assert.equal(store.getSnapshot().messages[0].turnId, undefined);

  // Contrast: explicit turnId on an ordinary message is preserved intact.
  h.host.appendMessage({
    id: 'normal-1',
    role: 'assistant',
    turnId: 'turn-explicit-42',
    blocks: [{ type: 'text', text: 'Normal reply' }],
  });
  assert.equal(h.I.state.messages[1].turnId, 'turn-explicit-42');
  assert.equal(store.getSnapshot().messages[1].turnId, 'turn-explicit-42');
  assert.equal(store.counts.ingestLegacyProps, 0);
});

test('non-message slice updates patch only target slices, hidden mutations reconcile on reveal, and store switch releases audio lease', () => {
  const h = createHostHarness({ storeMode: 'store' });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];
  const base = { ...store.counts };

  // setViewProps with surface-only key patches ONLY surface slice.
  h.host.setViewProps({ chatSurfaceMode: 'full' });
  assert.equal(store.counts.patchSurface, base.patchSurface + 1);
  assert.equal(store.counts.patchComposer, base.patchComposer);
  assert.equal(store.counts.patchExtensions, base.patchExtensions);
  assert.equal(store.counts.patchChrome, base.patchChrome);
  assert.equal(store.counts.setHandlers, base.setHandlers);
  assert.equal(store.counts.replaceMessages, base.replaceMessages);
  assert.equal(store.getSnapshot().surface.chatSurfaceMode, 'full');

  // Composer-only mutation patches ONLY composer slice.
  h.host.setComposerHidden(true);
  assert.equal(store.counts.patchComposer, base.patchComposer + 1);
  assert.equal(store.counts.patchSurface, base.patchSurface + 1);
  assert.equal(store.counts.replaceMessages, base.replaceMessages);
  assert.equal(store.getSnapshot().composer.composerHidden, true);

  // Extensions-only mutation patches ONLY extensions slice.
  h.host.setTranslateEnabled(true, { persist: false, syncBridge: false });
  assert.equal(store.counts.patchExtensions, base.patchExtensions + 1);
  assert.equal(store.counts.replaceMessages, base.replaceMessages);
  assert.equal(store.getSnapshot().extensions.translateEnabled, true);

  // Mutations while overlay is hidden do not touch store until revealed.
  h.overlayEl.hidden = true;
  const countsWhenHidden = { ...store.counts };
  h.host.appendMessage({
    id: 'hidden-msg-1',
    role: 'assistant',
    blocks: [{ type: 'text', text: 'arrived while hidden' }],
  });
  h.host.setComposerHidden(false);
  assert.equal(store.counts.appendMessage, countsWhenHidden.appendMessage);
  assert.equal(store.counts.replaceMessages, countsWhenHidden.replaceMessages);
  assert.equal(store.counts.patchComposer, countsWhenHidden.patchComposer);

  // Revealing overlay reconciles hidden changes without ingestLegacyProps.
  h.overlayEl.hidden = false;
  h.I.renderWindow();
  assert.equal(store.getSnapshot().messages.some((m) => m.id === 'hidden-msg-1'), true);
  assert.equal(store.getSnapshot().composer.composerHidden, false);
  assert.equal(store.counts.ingestLegacyProps, 0);

  // Scalar drift: participant name change syncs chrome automatically on next incremental append.
  const chromeBeforeNameChange = store.counts.patchChrome;
  h.window.appState.lanlan_name = 'Yui';
  h.host.appendMessage({
    id: 'post-rename-1',
    role: 'assistant',
    blocks: [{ type: 'text', text: 'new name' }],
  });
  assert.equal(store.counts.patchChrome, chromeBeforeNameChange + 1);
  assert.equal(store.getSnapshot().chrome.assistantName, 'Yui');

  // Switching NekoChatWindow API releases active audio lease and disposes old store before re-mounting.
  h.I.handleAudioMessageActiveChange(true, 'recording');
  assert.equal(h.I.state.audioMessageActive, true);
  h.window.NekoChatWindow = h.makeNekoChatWindowApi('store');
  assert.equal(h.I.mountWindow(), true);
  assert.equal(store.isDisposed(), true, 'old owned ChatStore must be disposed on switch');
  assert.equal(h.I.state.audioMessageActive, false, 'active audio lease must be released before switching store');
  assert.deepEqual(
    h.audioLeaseSyncs[h.audioLeaseSyncs.length - 1],
    { active: false, phase: 'idle' },
  );
  assert.equal(h.createdStores.length, 2);
});

test('falls back smoothly to NekoChatWindow.mount() / mountChatWindow() when createStore/mountWithStore are absent or invalid', async () => {
  // 1) Legacy mount() fallback.
  const legacy = createHostHarness({ storeMode: 'legacy-mount' });
  assert.equal(legacy.I.mountWindow(), true);
  assert.equal(legacy.mountCalls.length, 1);
  assert.equal(legacy.mountCalls[0].root, legacy.rootEl);
  legacy.host.appendMessage({
    id: 'legacy-1',
    role: 'assistant',
    blocks: [{ type: 'text', text: 'via legacy mount' }],
  });
  assert.equal(legacy.mountCalls.length, 2);
  assert.equal(legacy.mountCalls[1].props.messages.length, 1);

  // 2) Legacy mountChatWindow() fallback.
  const legacyAlias = createHostHarness({ storeMode: 'legacy-mountChatWindow' });
  assert.equal(legacyAlias.I.mountWindow(), true);
  assert.equal(legacyAlias.mountCalls.length, 1);

  // 3) Invalid store stub falls back to mount() without throwing.
  const invalidStore = createHostHarness({ storeMode: 'invalid-store' });
  assert.equal(invalidStore.I.mountWindow(), true);
  assert.equal(invalidStore.mountWithStoreCalls.length, 0);
  assert.equal(invalidStore.mountCalls.length, 1);

  // 4) ensureBundleLoaded accepts a store-only NekoChatWindow API without legacy mount().
  const storeOnly = createHostHarness({ storeMode: 'none' });
  storeOnly.window.NekoChatWindow = {
    createStore: () => createInstrumentedChatStore(),
    mountWithStore: () => {},
  };
  const api = await storeOnly.I.ensureBundleLoaded();
  assert.strictEqual(api, storeOnly.window.NekoChatWindow);
});

test('waitForAssistantBubblesFlushed uses AssistantTurnPipeline.whenDrained() without setInterval polling on normal drain and reset cancel', async () => {
  const h = createHostHarness({ storeMode: 'store', withAdapter: true });
  assert.equal(typeof h.window.AssistantTurnPipeline.whenDrained, 'function');

  // 1) Normal drain: enqueue realistic bubble -> wait -> flushNow -> resolves drained:true with 0 leaked timers & 0 setInterval.
  h.window.AssistantTurnPipeline.beginTurn({ turnId: 'turn-drain-1' });
  h.window._assistantReplyQueue.push({ text: 'First sentence.', turnId: 'turn-drain-1' });
  const timeoutsBeforeNormal = h.timeouts.size;
  let resolvedNormal = null;
  const normalWait = h.I.waitForAssistantBubblesFlushed(4000).then((res) => {
    resolvedNormal = res;
    return res;
  });
  await flushMicrotasks();
  assert.equal(resolvedNormal, null, 'must stay pending while queue has unsent realistic bubbles');
  assert.equal(h.timeouts.size, timeoutsBeforeNormal + 1, 'exactly one deadline timeout should be armed while waiting');
  assert.equal(h.setIntervalCalls, 0, 'must never use 100ms setInterval polling');

  h.window.AssistantTurnPipeline.flushNow();
  const normalResult = await normalWait;
  assert.deepEqual({ ...normalResult }, { drained: true, cancelled: false });
  assert.equal(h.timeouts.size, timeoutsBeforeNormal, 'deadline timeout must be cleared when whenDrained resolves');
  assert.equal(h.setIntervalCalls, 0);

  // 2) Cancel on character-switch reset: revealPendingCompactSurfaceOpen and external seq-checked callers both abort cleanly.
  let galgameFetchCount = 0;
  h.I.fetchPendingIcebreakerGalgameHandoffOrLatest = () => {
    galgameFetchCount += 1;
  };
  h.I.state.galgameModeEnabled = true;
  h.I.compactSurfacePendingModelOpen = true;
  h.overlayEl.hidden = true;

  h.window.AssistantTurnPipeline.beginTurn({ turnId: 'turn-cancel-1' });
  h.window._assistantReplyQueue.push({ text: 'About to be interrupted.', turnId: 'turn-cancel-1' });

  const timeoutsBeforeCancel = h.timeouts.size;
  const seqBeforeReveal = h.I.state._galgameRequestSeq;
  assert.equal(h.I.revealPendingCompactSurfaceOpen(), true);

  // Also simulate an external caller (like resize-drag-and-api.js turn-end) that explicitly consumes `{ drained, cancelled }`.
  let externalFetchCalled = false;
  const externalSeq = h.I.state._galgameRequestSeq;
  const cancelWait = h.I.waitForAssistantBubblesFlushed(4000).then((res) => {
    if (res && res.cancelled) {
      h.I.handleCancelledGalgameBubbleWait(externalSeq);
      return res;
    }
    if (h.I.state._galgameRequestSeq === externalSeq) {
      externalFetchCalled = true;
    }
    return res;
  });

  await flushMicrotasks();
  assert.equal(h.setIntervalCalls, 0);

  // Character switch cancels the pipeline mid-wait.
  h.window.AssistantTurnPipeline.reset('character-switch');
  const cancelResult = await cancelWait;
  await flushMicrotasks();

  assert.deepEqual({ ...cancelResult }, { drained: false, cancelled: true });
  assert.equal(h.timeouts.size, timeoutsBeforeCancel, 'deadline timeouts must be cleared on cancel');
  assert.ok(
    h.I.state._galgameRequestSeq > seqBeforeReveal,
    'revealPendingCompactSurfaceOpen must advance _galgameRequestSeq on cancelled wait so stale fetches abort',
  );
  assert.equal(galgameFetchCount, 0, 'revealPendingCompactSurfaceOpen must NOT fetch galgame options after cancel');
  assert.equal(externalFetchCalled, false, 'external caller consuming cancelled must NOT fetch galgame options');
  assert.equal(h.setIntervalCalls, 0);

  // Positive control: when queue drains normally instead of cancelling, revealPendingCompactSurfaceOpen DOES fetch.
  h.I.compactSurfacePendingModelOpen = true;
  h.overlayEl.hidden = true;
  h.window.AssistantTurnPipeline.beginTurn({ turnId: 'turn-reveal-ok' });
  h.window._assistantReplyQueue.push({ text: 'Completed cleanly.', turnId: 'turn-reveal-ok' });
  assert.equal(h.I.revealPendingCompactSurfaceOpen(), true);
  h.window.AssistantTurnPipeline.flushNow();
  await flushMicrotasks();
  assert.equal(galgameFetchCount, 1, 'normal drain must allow revealPendingCompactSurfaceOpen to fetch galgame options');

  // 3) Pure waitForAssistantBubblesFlushed never mutates _galgameRequestSeq itself, and stale handleCancelledGalgameBubbleWait never clobbers a newer turn's seq.
  let resolveStaleDrain;
  h.window.AssistantTurnPipeline = {
    whenDrained: () => new Promise((resolve) => { resolveStaleDrain = resolve; }),
  };
  const timeoutsBeforeStale = h.timeouts.size;
  const oldSeq = h.I.state._galgameRequestSeq;
  const waitWithOldSeq = h.I.waitForAssistantBubblesFlushed(4000);
  // Newer turn advances seq before the stale wait resolves as cancelled.
  h.I.invalidatePendingGalgameRequest();
  const newerSeq = h.I.state._galgameRequestSeq;
  resolveStaleDrain({ drained: false, cancelled: true });
  const staleCancelResult = await waitWithOldSeq;
  assert.deepEqual({ ...staleCancelResult }, { drained: false, cancelled: true });
  assert.equal(h.I.handleCancelledGalgameBubbleWait(oldSeq), false, 'stale caller seq must be ignored');
  assert.equal(h.I.state._galgameRequestSeq, newerSeq, 'stale cancel must not clobber newer turn seq');
  assert.equal(h.timeouts.size, timeoutsBeforeStale);

  // 4) Hard timeout cap resolves without hanging and ignores late cancel.
  let resolveHungDrain;
  h.window.AssistantTurnPipeline = {
    whenDrained: () => new Promise((resolve) => { resolveHungDrain = resolve; }),
  };
  const seqBeforeTimeout = h.I.state._galgameRequestSeq;
  const existingTimerIds = new Set(h.timeouts.keys());
  const hungWait = h.I.waitForAssistantBubblesFlushed(1500);
  const addedTimerIds = Array.from(h.timeouts.keys()).filter((id) => !existingTimerIds.has(id));
  assert.equal(addedTimerIds.length, 1, 'waitForAssistantBubblesFlushed must arm exactly one deadline timer');
  const deadlineEntry = h.timeouts.get(addedTimerIds[0]);
  h.timeouts.delete(addedTimerIds[0]);
  deadlineEntry.fn();
  const timedOutResult = await hungWait;
  assert.deepEqual({ ...timedOutResult }, { drained: false, cancelled: false, timedOut: true });
  assert.equal(h.timeouts.has(addedTimerIds[0]), false);
  resolveHungDrain({ drained: false, cancelled: true });
  await flushMicrotasks();
  assert.equal(h.I.state._galgameRequestSeq, seqBeforeTimeout, 'late cancel after timeout must not bump seq');
});

test('waitForAssistantBubblesFlushed falls back safely without setInterval when AssistantTurnPipeline is absent', async () => {
  const h = createHostHarness({ storeMode: 'store', withAdapter: false });
  assert.equal(h.window.AssistantTurnPipeline, undefined);

  // 1) Already drained queue collapses immediately with 0 timers.
  const immediate = await h.I.waitForAssistantBubblesFlushed(2000);
  assert.deepEqual({ ...immediate }, { drained: true, cancelled: false });
  assert.equal(h.timeouts.size, 0);
  assert.equal(h.setIntervalCalls, 0);

  // 2) Busy legacy queue wakes on neko-realistic-queue-idle without polling and clears timers/listeners.
  h.window._assistantReplyQueue = [{ text: 'pending' }];
  h.window._isProcessingRealisticQueue = true;
  const idleWait = h.I.waitForAssistantBubblesFlushed(2000);
  assert.equal(h.setIntervalCalls, 0);
  assert.equal(h.timeouts.size, 1);

  h.window._assistantReplyQueue = [];
  h.window._isProcessingRealisticQueue = false;
  h.window.dispatchEvent({ type: 'neko-realistic-queue-idle' });
  const idleResult = await idleWait;
  assert.deepEqual({ ...idleResult }, { drained: true, cancelled: false });
  assert.equal(h.timeouts.size, 0);
  assert.equal((h.listeners.get('neko-realistic-queue-idle') || []).length, 0, 'idle listener must be removed');

  // 3) Busy legacy queue without idle event settles on maxWaitMs timeout and cleans up listener.
  h.window._assistantReplyQueue = [{ text: 'stuck' }];
  const timeoutWait = h.I.waitForAssistantBubblesFlushed(1000);
  assert.equal(h.setIntervalCalls, 0);
  assert.equal(h.timeouts.size, 1);
  h.fireAllTimeouts();
  const timeoutResult = await timeoutWait;
  assert.deepEqual({ ...timeoutResult }, { drained: false, cancelled: false, timedOut: true });
  assert.equal(h.timeouts.size, 0);
  assert.equal((h.listeners.get('neko-realistic-queue-idle') || []).length, 0);
});

test('static guard: message-bundle-actions-and-prompts.js contains zero setInterval polling in waitForAssistantBubblesFlushed', () => {
  const fnStart = ACTIONS_SRC.indexOf('I.waitForAssistantBubblesFlushed = function waitForAssistantBubblesFlushed');
  assert.ok(fnStart >= 0, 'waitForAssistantBubblesFlushed definition must exist');
  const fnEnd = ACTIONS_SRC.indexOf('function isNewUserIcebreakerChatMessage', fnStart);
  assert.ok(fnEnd > fnStart);
  const fnBody = ACTIONS_SRC.slice(fnStart, fnEnd);
  assert.equal(/\bsetInterval\s*\(/.test(fnBody), false, '100ms setInterval polling must be completely removed');
  assert.equal(fnBody.includes('AssistantTurnPipeline'), true, 'must prefer AssistantTurnPipeline.whenDrained()');
  assert.equal(fnBody.includes('whenDrained'), true);
});

test('clearMessages, rollbackDraft drift, and cancelled wait with visible galgame loading reconcile cleanly via slice APIs', async () => {
  const h = createHostHarness({ storeMode: 'store', withAdapter: true });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  // Seed rollbackDraft, then clear via handleComposerSubmit without an explicit composer renderWindow().
  h.I.state.pendingRollbackDrafts['req-rb-1'] = 'draft text';
  h.host.rollbackLastDraft('req-rb-1');
  assert.equal(store.getSnapshot().composer.rollbackDraft, 'draft text');

  h.I.state.onComposerSubmit = () => true;
  const composerBeforeSubmit = store.counts.patchComposer;
  h.I.handleComposerSubmit({ text: 'new message', requestId: 'req-rb-2', submitMethod: 'enter' });
  h.host.appendMessage({
    id: 'user-after-submit',
    role: 'user',
    blocks: [{ type: 'text', text: 'new message' }],
    status: 'sent',
  });
  assert.equal(store.counts.patchComposer, composerBeforeSubmit + 1, 'cleared rollbackDraft must drift-sync composer slice');
  assert.equal(store.getSnapshot().composer.rollbackDraft, undefined);

  // Pure waitForAssistantBubblesFlushed does NOT implicitly clear galgameOptionsLoading;
  // explicit caller cleanup via handleCancelledGalgameBubbleWait clears loading and patches extensions.
  h.I.state.galgameModeEnabled = true;
  h.I.state.galgameOptionsLoading = true;
  h.I.renderWindow({ type: 'patchSlices', slices: ['extensions'] });
  assert.equal(store.getSnapshot().extensions.galgameOptionsLoading, true);

  h.window.AssistantTurnPipeline.beginTurn({ turnId: 'turn-cancel-loading' });
  h.window._assistantReplyQueue.push({ text: 'Mid-turn', turnId: 'turn-cancel-loading' });
  const extBeforeCancel = store.counts.patchExtensions;
  const seqBeforePureCancel = h.I.state._galgameRequestSeq;
  const cancelledWait = h.I.waitForAssistantBubblesFlushed(4000);
  h.window.AssistantTurnPipeline.reset('voice-interrupt');
  const cancelRes = await cancelledWait;
  assert.deepEqual({ ...cancelRes }, { drained: false, cancelled: true });
  assert.equal(h.I.state._galgameRequestSeq, seqBeforePureCancel, 'pure wait must not implicitly mutate _galgameRequestSeq');
  assert.equal(store.getSnapshot().extensions.galgameOptionsLoading, true, 'pure wait must not implicitly clear galgameOptionsLoading');
  assert.equal(h.I.handleCancelledGalgameBubbleWait(seqBeforePureCancel), true);
  assert.equal(store.counts.patchExtensions, extBeforeCancel + 1);
  assert.equal(store.getSnapshot().extensions.galgameOptionsLoading, false);

  // clearMessages reconciles empty messages and cleared choicePrompt without ingestLegacyProps.
  h.host.setMiniGameInvitePrompt({
    sessionId: 'sess-1',
    gameType: 'soccer',
    options: [{ choice: 'accept', label: 'Play' }],
  });
  assert.ok(store.getSnapshot().extensions.choicePrompt);
  h.host.clearMessages();
  assert.equal(store.getSnapshot().messages.length, 0);
  assert.equal(store.getSnapshot().extensions.choicePrompt, null);
  assert.equal(store.counts.ingestLegacyProps, 0);
});

test('scalar and ref drift sync covers setAvatarToolMenuOpen/setCompactToolDrawerOpen, 0-message catLocalTextOnly, same-text _rollbackKey, and external I.state.messages replacement', () => {
  const h = createHostHarness({ storeMode: 'store' });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  // 1) Mirror minimize-and-idle-dock.js setAvatarToolMenuOpen(true) / (false) & setCompactToolDrawerOpen(true):
  //    mutates I.state.compactChatState directly, then calls setViewProps({ *OpenRequest }).
  assert.equal(store.getSnapshot().surface.compactChatState, 'default');
  const surfaceBeforeAvatarMenu = store.counts.patchSurface;
  h.I.state.compactChatState = 'input';
  h.host.setViewProps({
    avatarToolMenuOpenRequest: { id: 'req-avatar-1', open: true, reason: 'tutorial' },
  });
  assert.equal(store.counts.patchSurface, surfaceBeforeAvatarMenu + 1, 'drifted compactChatState must trigger patchSurface');
  assert.equal(store.getSnapshot().surface.compactChatState, 'input');
  assert.equal(store.getSnapshot().extensions.avatarToolRequests.avatarToolMenuOpenRequest.open, true);

  // Home-tutorial close restores compactChatState back to 'default' before calling setViewProps({ avatarToolMenuOpenRequest }).
  h.I.state.compactChatState = 'default';
  h.host.setViewProps({
    avatarToolMenuOpenRequest: { id: 'req-avatar-2', open: false, reason: 'tutorial-close' },
  });
  assert.equal(store.counts.patchSurface, surfaceBeforeAvatarMenu + 2);
  assert.equal(store.getSnapshot().surface.compactChatState, 'default');
  assert.equal(store.getSnapshot().extensions.avatarToolRequests.avatarToolMenuOpenRequest.open, false);

  // setCompactToolDrawerOpen(true) sets compactChatState = 'input' and calls setViewProps({ compactToolFanOpenRequest }).
  h.I.state.compactChatState = 'input';
  h.host.setViewProps({
    compactToolFanOpenRequest: { id: 'req-fan-1', open: true, reason: 'tutorial-fan' },
  });
  assert.equal(store.counts.patchSurface, surfaceBeforeAvatarMenu + 3);
  assert.equal(store.getSnapshot().surface.compactChatState, 'input');
  assert.equal(store.getSnapshot().extensions.avatarToolRequests.compactToolDrawerOpenRequest.open, true);
  assert.equal(store.getSnapshot().extensions.avatarToolRequests.compactToolFanOpenRequest.open, true);
  h.host.setViewProps({
    compactToolDrawerOpenRequest: { id: 'drawer-new', open: false },
    compactToolFanOpenRequest: { id: 'ignored-legacy', open: true },
  });
  assert.equal(store.getSnapshot().extensions.avatarToolRequests.compactToolDrawerOpenRequest.open, false);
  assert.equal(store.getSnapshot().extensions.avatarToolRequests.compactToolFanOpenRequest.id, 'drawer-new');
  h.host.setViewProps({ compactToolFanOpenRequest: { id: 'older-desktop', open: true } });
  assert.equal(store.getSnapshot().extensions.avatarToolRequests.compactToolDrawerOpenRequest.id, 'older-desktop');

  // Direct setViewProps({ chatSurfaceMode: 'full' }) must patchSurface ONCE (no duplicate drift patch).
  const surfaceBeforeDirect = store.counts.patchSurface;
  h.host.setViewProps({ chatSurfaceMode: 'full' });
  assert.equal(store.counts.patchSurface, surfaceBeforeDirect + 1, 'direct surface setViewProps must not double-patch surface');
  assert.equal(store.getSnapshot().surface.chatSurfaceMode, 'full');

  // 2) catLocalTextOnly enabled with 0 cat messages still syncs surface slice on non-surface incremental render.
  h.setCatLocal(true, []);
  const surfaceBeforeCat = store.counts.patchSurface;
  h.host.setTranslateEnabled(true, { persist: false, syncBridge: false });
  assert.equal(store.counts.patchSurface, surfaceBeforeCat + 1, '0-message catLocalTextOnly drift must sync surface');
  assert.equal(store.getSnapshot().surface.catLocalTextOnly, true);
  h.setCatLocal(false, []);
  h.host.setTranslateEnabled(false, { persist: false, syncBridge: false });
  assert.equal(store.getSnapshot().surface.catLocalTextOnly, false);

  // 3) Same-text rollback where only _rollbackKey changes still triggers composer slice drift sync.
  h.I.state.pendingRollbackDrafts['req-same-1'] = 'same draft text';
  h.host.rollbackLastDraft('req-same-1');
  const firstRollbackKey = store.getSnapshot().composer._rollbackKey;
  assert.equal(store.getSnapshot().composer.rollbackDraft, 'same draft text');
  const composerBeforeSecondKey = store.counts.patchComposer;
  h.I.state._rollbackKey = `${firstRollbackKey}-second`;
  h.host.appendMessage({
    id: 'msg-after-key-change',
    role: 'assistant',
    blocks: [{ type: 'text', text: 'check key drift' }],
  });
  assert.equal(store.counts.patchComposer, composerBeforeSecondKey + 1, 'same-text _rollbackKey change must sync composer');
  assert.equal(store.getSnapshot().composer._rollbackKey, `${firstRollbackKey}-second`);

  // 4) External direct reassignment of I.state.messages reconciles on hintless renderWindow().
  const replaceBeforeExternal = store.counts.replaceMessages;
  const externalMsg = h.I.normalizeMessage({
    id: 'external-direct-1',
    role: 'assistant',
    blocks: [{ type: 'text', text: 'injected directly' }],
  }, 100);
  h.I.state.messages = [externalMsg];
  h.I.renderWindow();
  assert.equal(store.counts.replaceMessages, replaceBeforeExternal + 1, 'hintless renderWindow must detect external I.state.messages ref swap');
  assert.equal(store.getSnapshot().messages.length, 1);
  assert.equal(store.getSnapshot().messages[0].id, 'external-direct-1');

  // Hintless renderWindow when data changed (external ref swap above) bumped errorResetSeq without ingestLegacyProps.
  assert.equal(store.counts.ingestLegacyProps, 0);

  // Hintless renderWindow when I.state.messages ref AND all slices are unchanged skips replaceMessages
  // while still advancing errorResetSeq so ChatErrorBoundary can recover from transient render errors.
  const seqBeforeUnchangedRender = store.getErrorResetSeq();
  h.I.renderWindow();
  assert.equal(store.counts.replaceMessages, replaceBeforeExternal + 1, 'unchanged I.state.messages ref must not trigger redundant replaceMessages');
  assert.equal(store.getErrorResetSeq(), seqBeforeUnchangedRender + 1, 'unchanged hintless renderWindow must advance errorResetSeq');
  assert.equal(store.getSnapshot().messages.length, 1);
  assert.equal(store.getSnapshot().messages[0].id, 'external-direct-1');
});

test('updateMessage renaming message id replaces store list instead of keeping stale id via patchMessage', () => {
  const h = createHostHarness({ storeMode: 'store' });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  h.host.appendMessage({
    id: 'temporary',
    role: 'user',
    sortKey: 10,
    blocks: [{ type: 'text', text: 'optimistic send' }],
  });
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['temporary']);

  const patchBeforeRename = store.counts.patchMessage;
  const replaceBeforeRename = store.counts.replaceMessages;
  const renamed = h.host.updateMessage('temporary', {
    id: 'confirmed',
    blocks: [{ type: 'text', text: 'confirmed send' }],
  });
  assert.equal(renamed.id, 'confirmed');
  assert.equal(store.counts.patchMessage, patchBeforeRename, 'id rename must NOT take store.patchMessage fast path');
  assert.equal(store.counts.replaceMessages, replaceBeforeRename + 1, 'id rename must reconcile store via replaceMessages');
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['confirmed']);
  assert.equal(store.getSnapshot().messages[0].blocks[0].text, 'confirmed send');

  // Removing the renamed ID now cleanly removes the bubble from both host and store.
  assert.equal(h.host.removeMessage('confirmed'), true);
  assert.equal(h.I.state.messages.length, 0);
  assert.equal(store.getSnapshot().messages.length, 0);

  // Rejected rename (empty blocks with status='sent') drops only the renamed message,
  // preserving any pre-existing message that already holds the target ID.
  h.host.appendMessage({
    id: 'existing-confirmed',
    role: 'user',
    sortKey: 20,
    blocks: [{ type: 'text', text: 'keep me' }],
  });
  h.host.appendMessage({
    id: 'temp-empty',
    role: 'user',
    sortKey: 21,
    status: 'sending',
    blocks: [],
  });
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['existing-confirmed', 'temp-empty']);

  const rejected = h.host.updateMessage('temp-empty', {
    id: 'existing-confirmed',
    status: 'sent',
    blocks: [],
  });
  assert.equal(rejected, null);
  assert.deepEqual(h.I.state.messages.map((m) => m.id), ['existing-confirmed']);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['existing-confirmed']);
  assert.equal(store.counts.ingestLegacyProps, 0);
});

test('hintless renderWindow with unchanged data advances errorResetSeq for ChatErrorBoundary recovery without affecting streaming hot paths', () => {
  const h = createHostHarness({ storeMode: 'store' });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  // Seed non-default composer placeholder and custom handler so recovery ingest proves
  // buildErrorResetLegacyProps rebuilds every non-message slice faithfully without wiping fields.
  const customPowerDetailHandler = () => {};
  h.host.setViewProps({
    inputPlaceholder: 'Custom placeholder text',
    onOpenPowerDetail: customPowerDetailHandler,
  });
  assert.equal(store.getSnapshot().composer.inputPlaceholder, 'Custom placeholder text');
  assert.equal(store.getSnapshot().handlers.onOpenPowerDetail, customPowerDetailHandler);

  h.host.appendMessage({
    id: 'm-recover-1',
    role: 'assistant',
    status: 'streaming',
    blocks: [{ type: 'text', text: 'initial chunk' }],
  });
  h.host.updateMessage('m-recover-1', {
    status: 'sent',
    blocks: [{ type: 'text', text: 'final chunk' }],
  });
  assert.equal(store.counts.ingestLegacyProps, 0, 'streaming hot paths must never call ingestLegacyProps');

  // 1) Transient non-data render error recovery: hintless renderWindow() with unchanged data
  //    must still bump errorResetSeq while preserving messages, composer placeholder, and handlers.
  const seqBeforeRecovery = store.getErrorResetSeq();
  const replaceBeforeRecovery = store.counts.replaceMessages;
  h.I.renderWindow();
  assert.equal(store.getErrorResetSeq(), seqBeforeRecovery + 1, 'unchanged hintless renderWindow must bump errorResetSeq');
  assert.equal(store.counts.replaceMessages, replaceBeforeRecovery, 'unchanged hintless renderWindow must not re-run replaceMessages');
  assert.equal(store.counts.ingestLegacyProps, 1);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m-recover-1']);
  assert.equal(store.getSnapshot().composer.inputPlaceholder, 'Custom placeholder text');
  assert.equal(store.getSnapshot().handlers.onOpenPowerDetail, customPowerDetailHandler);

  // 1b) Explicit patchSlices refresh with unchanged values (setViewProps({}) or same scalar)
  //     must also advance errorResetSeq without re-importing messages or dropping non-message slices.
  const seqBeforeEmptyPatchSlices = store.getErrorResetSeq();
  const replaceBeforeEmptyPatchSlices = store.counts.replaceMessages;
  h.host.setViewProps({});
  assert.equal(store.getErrorResetSeq(), seqBeforeEmptyPatchSlices + 1, 'setViewProps({}) must bump errorResetSeq');
  assert.equal(store.counts.replaceMessages, replaceBeforeEmptyPatchSlices, 'unchanged setViewProps({}) must not re-run replaceMessages');
  assert.equal(store.getSnapshot().composer.inputPlaceholder, 'Custom placeholder text');
  assert.equal(store.getSnapshot().handlers.onOpenPowerDetail, customPowerDetailHandler);

  const seqBeforeSameValuePatch = store.getErrorResetSeq();
  h.host.setViewProps({ chatSurfaceMode: store.getSnapshot().surface.chatSurfaceMode });
  assert.equal(store.getErrorResetSeq(), seqBeforeSameValuePatch + 1, 'unchanged known-key setViewProps must bump errorResetSeq');
  assert.equal(store.counts.replaceMessages, replaceBeforeEmptyPatchSlices);
  assert.equal(store.getSnapshot().composer.inputPlaceholder, 'Custom placeholder text');
  assert.equal(store.getSnapshot().handlers.onOpenPowerDetail, customPowerDetailHandler);

  // 2) Hintless renderWindow() when a slice actually changed advances errorResetSeq via slice patch
  //    alone — zero extra ingestLegacyProps calls.
  const ingestBeforeChangedHintless = store.counts.ingestLegacyProps;
  h.I.state.compactChatState = 'input';
  const seqBeforeSliceChange = store.getErrorResetSeq();
  h.I.renderWindow();
  assert.equal(store.getErrorResetSeq(), seqBeforeSliceChange + 1);
  assert.equal(store.counts.ingestLegacyProps, ingestBeforeChangedHintless, 'changed hintless renderWindow must not call ingestLegacyProps');

  // 3) Cat-local mode with unchanged cat messages: replaceMessages is a no-op on equal list,
  //    so unchanged hintless renderWindow() must still bump errorResetSeq.
  h.setCatLocal(true, [{ id: 'cat-1', role: 'assistant', author: 'Cat', time: '10:00', blocks: [{ type: 'text', text: 'meow' }] }]);
  h.I.renderWindow(); // changes catLocalTextOnly + adds cat-1 -> slice change bumps errorResetSeq without ingestLegacyProps
  assert.equal(store.counts.ingestLegacyProps, ingestBeforeChangedHintless);
  const seqBeforeCatUnchanged = store.getErrorResetSeq();
  h.I.renderWindow(); // identical cat-local state -> must still bump errorResetSeq
  assert.equal(store.getErrorResetSeq(), seqBeforeCatUnchanged + 1);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m-recover-1', 'cat-1']);

  // 4) Returning to incremental streaming hot paths keeps ingestLegacyProps untouched.
  h.setCatLocal(false, []);
  h.I.renderWindow();
  const ingestBeforeStream = store.counts.ingestLegacyProps;
  h.host.appendMessage({
    id: 'm-recover-2',
    role: 'assistant',
    status: 'streaming',
    blocks: [{ type: 'text', text: 'stream A' }],
  });
  h.host.updateMessage('m-recover-2', {
    status: 'streaming',
    blocks: [{ type: 'text', text: 'stream AB' }],
  });
  h.host.setViewProps({ translateEnabled: true });
  assert.equal(store.counts.ingestLegacyProps, ingestBeforeStream, 'incremental hot paths and changing setViewProps must never trigger ingestLegacyProps');
});

test('syncChatStore marks messagesDirty and nonMessageDirty on mid-render throw so next render self-heals', () => {
  const h = createHostHarness({ storeMode: 'store' });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  h.host.appendMessage({
    id: 'm0',
    role: 'user',
    sortKey: 1,
    blocks: [{ type: 'text', text: 'baseline' }],
  });
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m0']);

  // 1) Transient throw inside patchSurface during drifted-scalar sync before store.appendMessage.
  const origPatchSurface = store.patchSurface;
  let failPatchSurfaceOnce = true;
  store.patchSurface = (patch) => {
    if (failPatchSurfaceOnce) {
      failPatchSurfaceOnce = false;
      throw new Error('simulated transient zod surface parse error');
    }
    return origPatchSurface(patch);
  };

  h.I.state.compactChatState = 'input';
  assert.throws(() => {
    h.host.appendMessage({
      id: 'm1',
      role: 'assistant',
      sortKey: 2,
      blocks: [{ type: 'text', text: 'lost without dirty mark' }],
    });
  }, /simulated transient zod surface parse error/);
  assert.deepEqual(h.I.state.messages.map((m) => m.id), ['m0', 'm1']);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m0']);

  // Next incremental append must self-heal m1 + surface state via replaceMessages + syncAllNonMessageSlices.
  const replaceBeforeHeal = store.counts.replaceMessages;
  h.host.appendMessage({
    id: 'm2',
    role: 'assistant',
    sortKey: 3,
    blocks: [{ type: 'text', text: 'heals m1 too' }],
  });
  assert.equal(store.counts.replaceMessages, replaceBeforeHeal + 1, 'recovery render must reconcile full list');
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m0', 'm1', 'm2']);
  assert.equal(store.getSnapshot().surface.compactChatState, 'input');

  // Subsequent append returns to O(1) incremental store.appendMessage.
  const appendBeforeSteady = store.counts.appendMessage;
  h.host.appendMessage({
    id: 'm3',
    role: 'user',
    sortKey: 4,
    blocks: [{ type: 'text', text: 'back to incremental' }],
  });
  assert.equal(store.counts.replaceMessages, replaceBeforeHeal + 1);
  assert.equal(store.counts.appendMessage, appendBeforeSteady + 1);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m0', 'm1', 'm2', 'm3']);

  // 2) Transient throw inside store.appendMessage itself also self-heals on the next render.
  const origAppendMessage = store.appendMessage;
  let failAppendOnce = true;
  store.appendMessage = (raw) => {
    if (failAppendOnce) {
      failAppendOnce = false;
      throw new Error('simulated transient append failure');
    }
    return origAppendMessage(raw);
  };
  assert.throws(() => {
    h.host.appendMessage({
      id: 'm4',
      role: 'assistant',
      sortKey: 5,
      blocks: [{ type: 'text', text: 'failed append' }],
    });
  }, /simulated transient append failure/);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m0', 'm1', 'm2', 'm3']);

  h.host.appendMessage({
    id: 'm5',
    role: 'assistant',
    sortKey: 6,
    blocks: [{ type: 'text', text: 'heals m4 too' }],
  });
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m0', 'm1', 'm2', 'm3', 'm4', 'm5']);
  assert.equal(store.counts.ingestLegacyProps, 0);
});

test('invalid createStore fallback caches rejected api without repeatedly creating stores or releasing active audio lease', () => {
  const h = createHostHarness({ storeMode: 'invalid-store' });
  let invalidCreateCalls = 0;
  let invalidDisposeCalls = 0;
  const origApi = h.window.NekoChatWindow;
  const brokenApi = {
    createStore() {
      invalidCreateCalls += 1;
      return {
        invalid: true,
        dispose() { invalidDisposeCalls += 1; },
      };
    },
    mountWithStore: origApi.mountWithStore,
    mount: origApi.mount,
  };
  h.window.NekoChatWindow = brokenApi;

  assert.equal(h.I.mountWindow(), true);
  assert.equal(invalidCreateCalls, 1);
  assert.equal(invalidDisposeCalls, 1);
  assert.equal(h.mountCalls.length, 1);
  assert.equal(h.mountWithStoreCalls.length, 0);

  // Start an active voice recording lease with a deferred empty target, then stream multiple updates on the legacy fallback.
  h.I.state.onComposerAudioMessage = () => Promise.resolve();
  h.I.state.audioMessageTarget = 'neko';
  h.I.handleAudioMessageActiveChange(true, 'recording');
  h.I.state.deferredAudioMessageTarget = '';
  const activeSyncsBeforeStream = h.audioLeaseSyncs.length;
  h.host.appendMessage({
    id: 'stream-fallback-1',
    role: 'assistant',
    status: 'streaming',
    blocks: [{ type: 'text', text: 'chunk 1' }],
  });
  h.host.updateMessage('stream-fallback-1', {
    status: 'streaming',
    blocks: [{ type: 'text', text: 'chunk 1 + 2' }],
  });
  h.host.updateMessage('stream-fallback-1', {
    status: 'sent',
    blocks: [{ type: 'text', text: 'chunk 1 + 2 + 3' }],
  });
  assert.equal(invalidCreateCalls, 1, 'rejected store api must not recreate invalid store on subsequent renders');
  assert.equal(h.audioLeaseSyncs.length, activeSyncsBeforeStream, 'legacy fallback streaming must NEVER release active audio recording lease');
  assert.equal(h.I.state.audioMessageActive, true);
  assert.equal(h.I.state.audioMessageTarget, 'neko', 'deferred target must remain pending while recording stays active');

  // Swapping to a brand-new healthy store API clears the rejection, releases the legacy lease once,
  // flushes deferredAudioMessageTarget='', and refreshes the new store composer BEFORE mountWithStore.
  const healthyStore = createInstrumentedChatStore();
  let healthyCreateCalls = 0;
  let audioTargetAtMount = 'UNSET';
  h.window.NekoChatWindow = {
    createStore() {
      healthyCreateCalls += 1;
      return healthyStore;
    },
    mountWithStore(root, store) {
      audioTargetAtMount = store.getSnapshot().composer.audioMessageTarget;
      h.mountWithStoreCalls.push({ root, store });
    },
    mount: origApi.mount,
  };
  assert.equal(h.I.mountWindow(), true);
  assert.equal(healthyCreateCalls, 1);
  assert.equal(h.mountWithStoreCalls.length, 1);
  assert.equal(h.I.chatStore, healthyStore);
  assert.equal(h.I.state.audioMessageActive, false, 'real transition to new store must release legacy audio lease');
  assert.equal(h.I.state.audioMessageTarget, '');
  assert.equal(audioTargetAtMount, undefined, 'new store composer must clear audioMessageTarget before mountWithStore');
  assert.equal(healthyStore.getSnapshot().composer.audioMessageTarget, undefined);
  assert.equal(h.audioLeaseSyncs.length, activeSyncsBeforeStream + 1);
  assert.equal(h.audioLeaseSyncs[h.audioLeaseSyncs.length - 1].active, false);

  // Store-to-store root switch during an active audio draft with deferred empty target must also clear audioMessageTarget in the replacement store.
  h.I.state.audioMessageTarget = 'neko';
  h.I.handleAudioMessageActiveChange(true, 'preview');
  h.I.state.deferredAudioMessageTarget = '';
  const replacementStore = createInstrumentedChatStore();
  let replacementTargetAtMount = 'UNSET';
  h.window.NekoChatWindow = {
    createStore() {
      return replacementStore;
    },
    mountWithStore(root, store) {
      replacementTargetAtMount = store.getSnapshot().composer.audioMessageTarget;
      h.mountWithStoreCalls.push({ root, store });
    },
    mount: origApi.mount,
  };
  assert.equal(h.I.mountWindow(), true);
  assert.equal(healthyStore.isDisposed(), true);
  assert.equal(replacementTargetAtMount, undefined, 'replacement store composer must flush deferred empty audioMessageTarget before mount');
  assert.equal(replacementStore.getSnapshot().composer.audioMessageTarget, undefined);
});

test('initial createStore/init/mountWithStore failures fall back to legacy mount without breaking already-mounted sync throws', () => {
  // 1) createStore() throws -> falls back to legacy mount() and returns true.
  const h1 = createHostHarness({ storeMode: 'legacy-mount' });
  let createThrowsCalls = 0;
  h1.window.NekoChatWindow = {
    createStore() {
      createThrowsCalls += 1;
      throw new Error('createStore boom');
    },
    mountWithStore() {
      throw new Error('should not reach mountWithStore');
    },
    mount(root, props) {
      h1.mountCalls.push({ root, props });
    },
  };
  assert.equal(h1.I.mountWindow(), true);
  assert.equal(createThrowsCalls, 1);
  assert.equal(h1.mountCalls.length, 1);
  assert.equal(h1.I.chatStore || null, null);
  // Cached rejected API avoids retrying broken createStore() on subsequent renders.
  h1.host.appendMessage({ id: 'fallback-after-create-throw', role: 'user', blocks: [{ type: 'text', text: 'ok' }] });
  assert.equal(createThrowsCalls, 1);
  assert.equal(h1.mountCalls.length, 2);

  // 2) Initial mountWithStore() throws -> disposes created store, falls back to legacy mount().
  const h2 = createHostHarness({ storeMode: 'legacy-mount' });
  const disposedStore = createInstrumentedChatStore();
  let mountWithStoreThrowsCalls = 0;
  h2.window.NekoChatWindow = {
    createStore() {
      return disposedStore;
    },
    mountWithStore() {
      mountWithStoreThrowsCalls += 1;
      throw new Error('mountWithStore boom');
    },
    mount(root, props) {
      h2.mountCalls.push({ root, props });
    },
  };
  assert.equal(h2.I.mountWindow(), true);
  assert.equal(mountWithStoreThrowsCalls, 1);
  assert.equal(disposedStore.isDisposed(), true, 'failed mountWithStore must dispose store');
  assert.equal(h2.mountCalls.length, 1);
  assert.equal(h2.I.chatStore || null, null);

  // 3) Initial store init throws and NO legacy mount() exists -> returns false cleanly (no uncaught throw).
  const h3 = createHostHarness({ storeMode: 'none' });
  const initFailStore = createInstrumentedChatStore();
  initFailStore.patchSurface = () => { throw new Error('init patchSurface boom'); };
  h3.window.NekoChatWindow = {
    createStore() {
      return initFailStore;
    },
    mountWithStore() {},
  };
  assert.equal(h3.I.mountWindow(), false);
  assert.equal(initFailStore.isDisposed(), true);
  assert.equal(h3.I.mounted, false);

  // 4) Already-mounted store sync throw MUST propagate and MUST NOT fall back to legacy mount().
  const h4 = createHostHarness({ storeMode: 'store' });
  assert.equal(h4.I.mountWindow(), true);
  const liveStore = h4.createdStores[0];
  const origAppend = liveStore.appendMessage;
  let throwOnce = true;
  liveStore.appendMessage = (raw) => {
    if (throwOnce) {
      throwOnce = false;
      throw new Error('mounted sync boom');
    }
    return origAppend(raw);
  };
  assert.throws(() => {
    h4.host.appendMessage({ id: 'sync-err-1', role: 'user', blocks: [{ type: 'text', text: 'boom' }] });
  }, /mounted sync boom/);
  assert.equal(h4.mountCalls.length, 0, 'ordinary sync throw on mounted store must NOT switch to legacy mount()');
  assert.equal(h4.I.chatStore, liveStore);
  assert.equal(h4.I.mounted, true);
});

test('#4958 #2: explicit caller cancellation stays resilient even if renderWindow throws', async () => {
  const h = createHostHarness({ storeMode: 'store', withAdapter: true });
  assert.equal(h.I.mountWindow(), true);

  h.I.state.galgameModeEnabled = true;
  h.I.state.galgameOptionsLoading = true;
  const seqBefore = h.I.state._galgameRequestSeq;

  const origRenderWindow = h.I.renderWindow;
  h.I.renderWindow = () => {
    throw new Error('render boom during cancel');
  };

  h.window.AssistantTurnPipeline.beginTurn({ turnId: 'turn-cancel-throw' });
  h.window._assistantReplyQueue.push({ text: 'Pending', turnId: 'turn-cancel-throw' });
  const waitPromise = h.I.waitForAssistantBubblesFlushed(4000);

  h.window.AssistantTurnPipeline.reset('character-switch');
  const result = await waitPromise;
  assert.deepEqual({ ...result }, { drained: false, cancelled: true });
  assert.equal(h.I.state._galgameRequestSeq, seqBefore, 'pure wait must leave seq untouched until caller handles cancel');
  assert.equal(h.I.handleCancelledGalgameBubbleWait(seqBefore), true);
  h.I.renderWindow = origRenderWindow;

  assert.equal(h.I.state._galgameRequestSeq, seqBefore + 1, 'caller cancel handler must advance galgame seq');
  assert.equal(h.I.state.galgameOptionsLoading, false, 'caller cancel handler must still clear galgame loading');
});

test('CodeRabbit R2 invariants: store read-method check, dirty patchSlices reset, failed switch audio draft preservation, no-fallback store preservation, and real root swap', () => {
  // 1) isValidChatStore rejects stores missing any of the 4 React render methods (getSnapshot/subscribeSlice/getErrorResetSeq/subscribeErrorReset).
  for (const missingMethod of ['getSnapshot', 'subscribeSlice', 'getErrorResetSeq', 'subscribeErrorReset']) {
    const hMiss = createHostHarness({ storeMode: 'legacy-mount' });
    const incomplete = createInstrumentedChatStore();
    delete incomplete[missingMethod];
    hMiss.window.NekoChatWindow = {
      createStore: () => incomplete,
      mountWithStore(root, store) { hMiss.mountWithStoreCalls.push({ root, store }); },
      mount(root, props) { hMiss.mountCalls.push({ root, props }); },
    };
    assert.equal(hMiss.I.mountWindow(), true);
    assert.equal(hMiss.mountWithStoreCalls.length, 0, `store missing ${missingMethod} must be rejected`);
    assert.equal(incomplete.isDisposed(), true, `rejected store missing ${missingMethod} must be disposed`);
    assert.equal(hMiss.mountCalls.length, 1, `store missing ${missingMethod} must fall back to legacy mount`);
  }

  // 2) Dirty-state patchSlices reconciliation with identical content still advances errorResetSeq.
  const hDirty = createHostHarness({ storeMode: 'store' });
  assert.equal(hDirty.I.mountWindow(), true);
  const dirtyStore = hDirty.createdStores[0];
  hDirty.host.appendMessage({ id: 'dirty-1', role: 'assistant', blocks: [{ type: 'text', text: 'steady' }] });
  const origPatchSurface = dirtyStore.patchSurface;
  let throwSurfaceOnce = true;
  dirtyStore.patchSurface = (patch) => {
    if (throwSurfaceOnce) {
      throwSurfaceOnce = false;
      throw new Error('simulated transient surface zod error');
    }
    return origPatchSurface(patch);
  };
  assert.throws(() => {
    hDirty.host.setViewProps({ compactInputLocked: true });
  }, /simulated transient surface zod error/);
  // Restore original value (compactInputLocked was false) and trigger an explicit patchSlices refresh while messagesDirty === true.
  const seqBeforeDirtyRefresh = dirtyStore.getErrorResetSeq();
  hDirty.host.setViewProps({ compactInputLocked: false });
  assert.equal(dirtyStore.getErrorResetSeq(), seqBeforeDirtyRefresh + 1, 'dirty patchSlices refresh restoring equal values must advance errorResetSeq');
  assert.deepEqual(dirtyStore.getSnapshot().messages.map((m) => m.id), ['dirty-1']);

  // 3) Failed mountWithStore falling back to legacy mount() on the same root must preserve active audio draft & deferred target.
  const hDraft = createHostHarness({ storeMode: 'legacy-mount' });
  assert.equal(hDraft.I.mountWindow(), true);
  hDraft.I.state.onComposerAudioMessage = () => Promise.resolve();
  hDraft.I.state.audioMessageTarget = 'neko';
  hDraft.I.handleAudioMessageActiveChange(true, 'recording');
  hDraft.I.state.deferredAudioMessageTarget = '';
  const failingMountStore = createInstrumentedChatStore();
  hDraft.window.NekoChatWindow = {
    createStore: () => failingMountStore,
    mountWithStore() {
      throw new Error('mountWithStore boom during active draft');
    },
    mount(root, props) {
      hDraft.mountCalls.push({ root, props });
    },
  };
  assert.equal(hDraft.I.mountWindow(), true);
  assert.equal(failingMountStore.isDisposed(), true);
  assert.equal(hDraft.I.state.audioMessageActive, true, 'failed mountWithStore fallback must keep active recording lease');
  assert.equal(hDraft.I.state.audioMessageTarget, 'neko', 'failed mountWithStore fallback must not overwrite audioMessageTarget with deferred empty target');
  assert.equal(hDraft.I.state.deferredAudioMessageTarget, '', 'deferredAudioMessageTarget must remain pending');
  assert.equal(hDraft.mountCalls[hDraft.mountCalls.length - 1].props.audioMessageTarget, 'neko');

  // 4) Replacement store-only API (NO legacy mount) failing on same root must preserve & keep syncing healthy old store, return true, and allow retry.
  const hKeep = createHostHarness({ storeMode: 'store' });
  assert.equal(hKeep.I.mountWindow(), true);
  const originalHealthyStore = hKeep.createdStores[0];
  hKeep.I.state.onComposerAudioMessage = () => Promise.resolve();
  hKeep.I.state.audioMessageTarget = 'neko';
  hKeep.I.handleAudioMessageActiveChange(true, 'recording');
  let failCandidateOnce = true;
  let candidateCreateAttempts = 0;
  const retryableStore = createInstrumentedChatStore();
  hKeep.window.NekoChatWindow = {
    createStore() {
      candidateCreateAttempts += 1;
      if (failCandidateOnce) {
        failCandidateOnce = false;
        const badInitStore = createInstrumentedChatStore();
        badInitStore.patchSurface = () => { throw new Error('transient candidate init failure'); };
        return badInitStore;
      }
      return retryableStore;
    },
    mountWithStore(root, store) {
      hKeep.mountWithStoreCalls.push({ root, store });
    },
  };
  hKeep.host.appendMessage({ id: 'keep-mid-1', role: 'user', blocks: [{ type: 'text', text: 'during failed candidate' }] });
  assert.equal(originalHealthyStore.isDisposed(), false, 'old healthy store on same root must NOT be disposed without a fallback');
  assert.equal(hKeep.I.chatStore, originalHealthyStore);
  assert.equal(hKeep.I.state.audioMessageActive, true, 'audio lease on preserved store must stay active');
  assert.deepEqual(
    originalHealthyStore.getSnapshot().messages.map((m) => m.id),
    ['keep-mid-1'],
    'preserved same-root store must continue syncing live messages instead of freezing'
  );
  // Next render retries the candidate API and succeeds cleanly with the new message intact.
  assert.equal(hKeep.I.mountWindow(), true);
  assert.equal(candidateCreateAttempts, 2);
  assert.equal(originalHealthyStore.isDisposed(), true, 'old store is disposed once replacement succeeds');
  assert.equal(hKeep.I.chatStore, retryableStore);
  assert.deepEqual(retryableStore.getSnapshot().messages.map((m) => m.id), ['keep-mid-1']);

  // 5) Fixed API with actual DOM root replacement (domById.set('react-chat-window-root', newRoot)) triggers remount on newRoot, disposes old store, and flushes deferred audio target.
  const hRoot = createHostHarness({ storeMode: 'store' });
  assert.equal(hRoot.I.mountWindow(), true);
  const storeOnOldRoot = hRoot.createdStores[0];
  const fixedApi = hRoot.window.NekoChatWindow;
  hRoot.I.state.onComposerAudioMessage = () => Promise.resolve();
  hRoot.I.state.audioMessageTarget = 'neko';
  hRoot.I.handleAudioMessageActiveChange(true, 'preview');
  hRoot.I.state.deferredAudioMessageTarget = '';

  const newRoot = { id: 'react-chat-window-root', querySelector: () => null, contains: () => false };
  hRoot.domById.set('react-chat-window-root', newRoot);
  assert.equal(hRoot.I.mountWindow(), true);
  assert.equal(hRoot.window.NekoChatWindow, fixedApi, 'API identity stays unchanged while root changes');
  assert.equal(hRoot.createdStores.length, 2, 'replacing DOM root with same API must create a new store');
  const storeOnNewRoot = hRoot.createdStores[1];
  assert.equal(hRoot.mountWithStoreCalls[hRoot.mountWithStoreCalls.length - 1].root, newRoot);
  assert.equal(hRoot.mountWithStoreCalls[hRoot.mountWithStoreCalls.length - 1].store, storeOnNewRoot);
  assert.equal(storeOnOldRoot.isDisposed(), true);
  assert.equal(hRoot.I.state.audioMessageTarget, '');
  assert.equal(storeOnNewRoot.getSnapshot().composer.audioMessageTarget, undefined);
});

test('Preserved-store live sync across API/root interruptions and store-to-legacy fallback lease handoff', () => {
  // 1) Preserved same-root store during createStore throw, invalid store, and temporary undefined API
  //    stays synced (mountWindow() === true) and loses zero messages after original API returns.
  const h = createHostHarness({ storeMode: 'store' });
  const originalApi = h.window.NekoChatWindow;
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];
  h.host.appendMessage({ id: 'm1', role: 'user', blocks: [{ type: 'text', text: 'first' }] });

  // 1a) Replacement store-only API whose createStore throws
  h.window.NekoChatWindow = {
    createStore() { throw new Error('createStore boom'); },
    mountWithStore() {},
  };
  h.host.appendMessage({ id: 'm2', role: 'assistant', blocks: [{ type: 'text', text: 'during createStore throw' }] });
  assert.equal(h.I.mountWindow({ type: 'noop' }), true, 'preserved mounted store must report mounted=true');
  assert.equal(store.isDisposed(), false);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m1', 'm2']);

  // 1b) Replacement store-only API returning invalid store
  h.window.NekoChatWindow = {
    createStore() { return {}; },
    mountWithStore() {},
  };
  h.host.appendMessage({ id: 'm2b', role: 'user', blocks: [{ type: 'text', text: 'during invalid store' }] });
  assert.equal(h.I.mountWindow({ type: 'noop' }), true);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m1', 'm2', 'm2b']);

  // 1c) Temporarily absent window.NekoChatWindow
  h.window.NekoChatWindow = undefined;
  h.host.appendMessage({ id: 'm3', role: 'user', blocks: [{ type: 'text', text: 'during undefined api' }] });
  assert.equal(h.I.mountWindow({ type: 'noop' }), true);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m1', 'm2', 'm2b', 'm3']);

  // 1d) Restore original API -> incremental path stays in sync with zero lost messages.
  h.window.NekoChatWindow = originalApi;
  h.host.appendMessage({ id: 'm4', role: 'assistant', blocks: [{ type: 'text', text: 'after restore' }] });
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m1', 'm2', 'm2b', 'm3', 'm4']);

  // 2) Transient null DOM root while I.chatStore is mounted marks dirty so returning to same root reconciles missed messages.
  const savedRoot = h.domById.get('react-chat-window-root');
  h.domById.delete('react-chat-window-root');
  h.host.appendMessage({ id: 'm5', role: 'user', blocks: [{ type: 'text', text: 'during detached root' }] });
  assert.equal(h.I.mountWindow({ type: 'noop' }), false);
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m1', 'm2', 'm2b', 'm3', 'm4']);
  h.domById.set('react-chat-window-root', savedRoot);
  h.host.appendMessage({ id: 'm6', role: 'assistant', blocks: [{ type: 'text', text: 'after root reattached' }] });
  assert.deepEqual(store.getSnapshot().messages.map((m) => m.id), ['m1', 'm2', 'm2b', 'm3', 'm4', 'm5', 'm6']);

  // 3) Existing I.chatStore on same root + candidate mountWithStore() throws + legacy mount() fallback:
  //    Unlike legacy->failed-store->legacy (where mount.tsx ownsStore=true updates in-place),
  //    mountWithStore mounts with ownsStore=false so falling back to mount() creates a new internal store
  //    with a new ChatErrorBoundary key and unmounts the old AudioMessageComposer.
  //    Therefore the host must dispose both stores, release the audio lease, and flush deferredAudioMessageTarget
  //    before calling mount() so the fresh composer does not receive a stale audioMessageTarget.
  const hStoreToLegacy = createHostHarness({ storeMode: 'store' });
  assert.equal(hStoreToLegacy.I.mountWindow(), true);
  const oldStore = hStoreToLegacy.createdStores[0];
  hStoreToLegacy.I.state.onComposerAudioMessage = () => Promise.resolve();
  hStoreToLegacy.I.state.audioMessageTarget = 'neko';
  hStoreToLegacy.I.handleAudioMessageActiveChange(true, 'recording');
  hStoreToLegacy.I.state.deferredAudioMessageTarget = '';

  const failingCandidateStore = createInstrumentedChatStore();
  hStoreToLegacy.window.NekoChatWindow = {
    createStore: () => failingCandidateStore,
    mountWithStore() {
      throw new Error('candidate mountWithStore boom with legacy fallback');
    },
    mount(root, props) {
      hStoreToLegacy.mountCalls.push({ root, props });
    },
  };
  assert.equal(hStoreToLegacy.I.mountWindow(), true);
  assert.equal(failingCandidateStore.isDisposed(), true, 'failed candidate store must be disposed');
  assert.equal(oldStore.isDisposed(), true, 'old store must be disposed when handing off to legacy mount()');
  assert.equal(hStoreToLegacy.I.chatStore, null);
  assert.equal(hStoreToLegacy.I.mounted, true);
  assert.equal(hStoreToLegacy.I.state.audioMessageActive, false, 'audio lease must be released on store->legacy remount');
  assert.equal(hStoreToLegacy.I.state.audioMessageTarget, '', 'deferred target must flush before legacy mount()');
  assert.equal(hStoreToLegacy.I.state.deferredAudioMessageTarget, null);
  assert.equal(hStoreToLegacy.mountCalls.length, 1);
  assert.equal(hStoreToLegacy.mountCalls[0].props.audioMessageTarget, undefined, 'legacy mount() must not receive stale audioMessageTarget');
});

test('#4958 #1, #3 & #4918 B5: timeout cancels pipeline waiter, rollback reschedules GalGame, and captions push to store', async () => {
  const h = createHostHarness({ storeMode: 'store', withAdapter: true });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];
  const pipeline = h.window.AssistantTurnPipeline;

  // 1) Timeout on waitForAssistantBubblesFlushed immediately cancels the underlying whenDrained waiter (zero leak)
  pipeline.beginTurn({ turnId: 'turn-timeout-cancel' });
  h.window._assistantReplyQueue.push({ text: 'Slow queued item.', turnId: 'turn-timeout-cancel' });
  const existingTimers = new Set(h.timeouts.keys());
  const timedWait = h.I.waitForAssistantBubblesFlushed(1500, 'turn-timeout-cancel');
  assert.equal(pipeline.getPendingDrainWaiterCount(), 1, 'waiter should be registered while waiting');
  const addedTimerIds = Array.from(h.timeouts.keys()).filter((id) => !existingTimers.has(id));
  assert.equal(addedTimerIds.length, 1);
  h.timeouts.get(addedTimerIds[0]).fn();
  const timeoutResult = await timedWait;
  assert.equal(timeoutResult.drained, false);
  assert.equal(timeoutResult.cancelled, false);
  assert.equal(timeoutResult.timedOut, true);
  assert.equal(
    pipeline.getPendingDrainWaiterCount(),
    0,
    'waitForAssistantBubblesFlushed timeout must immediately unregister pipeline drain waiter',
  );
  pipeline.reset('test-cleanup');

  // 2) #4918 B5: adapter emitCompactCaptionUpdate pushes directly into store.setCaption; clearMessages resets it to null
  pipeline.beginTurn({ turnId: 'turn-caption-store' });
  h.window.appendMessage('这是推送到 store 的字幕。', 'assistant', true, {
    ui_enabled: false,
    tts_enabled: true,
    turn_id: 'turn-caption-store',
  });
  const syncedCaption = store.getSnapshot().caption;
  assert.ok(syncedCaption, 'adapter must push compact caption directly into store.setCaption');
  assert.equal(syncedCaption.turnId, 'turn-caption-store');
  assert.ok(syncedCaption.segmentId, 'pushed caption must carry segmentId');
  assert.equal(syncedCaption.text, '这是推送到 store 的字幕。');
  assert.equal(syncedCaption.isEnded, false);
  h.host.clearMessages();
  assert.equal(store.getSnapshot().caption, null, 'clearMessages must reset store caption slice to null');
  pipeline.reset('test-cleanup');

  // 3) #4958 #3: failed character-switch rollback reschedules interrupted GalGame options fetch
  let galgameRescheduleCalls = 0;
  h.I.fetchGalgameOptionsForLatestTurn = () => {
    galgameRescheduleCalls += 1;
    return Promise.resolve();
  };
  h.overlayEl.hidden = false;
  h.I.state.galgameModeEnabled = true;
  h.host.appendMessage({
    id: 'msg-rollback-galgame-1',
    role: 'assistant',
    turnId: 'turn-galgame-rollback',
    blocks: [{ type: 'text', text: '刚才说到哪里啦？' }],
    status: 'sent',
  });
  h.I.state.galgameOptionsLoading = true;
  const switchSnapshot = h.host.captureSwitchSnapshot();
  assert.equal(switchSnapshot.galgameOptionsLoading, true);
  assert.equal(switchSnapshot.hadAssistantTurnInMessages, true);

  // Switch clears messages and invalidates in-flight GalGame request
  h.host.clearMessages();
  assert.equal(h.I.state.galgameOptionsLoading, false);
  assert.equal(galgameRescheduleCalls, 0);

  // Rollback with rescheduleGalgame: false must NOT refetch
  h.host.restoreSwitchSnapshot(switchSnapshot, { rescheduleGalgame: false });
  await flushMicrotasks();
  assert.equal(galgameRescheduleCalls, 0);

  // Rollback with rescheduleGalgame: true reschedules GalGame options fetch after bubbles settle
  h.host.clearMessages();
  h.host.restoreSwitchSnapshot(switchSnapshot, { rescheduleGalgame: true });
  await flushMicrotasks();
  assert.equal(galgameRescheduleCalls, 1, 'failed switch rollback must reschedule interrupted GalGame options fetch');

  // 4) Host I.setCompactCaption accumulates multi-segment state + isTurnEnded and preserves it across store rebuild
  h.host.setCompactCaption({ turnId: 'turn-host-seg', segmentId: 'seg-1', text: 'PartOne', isEnded: false });
  h.host.setCompactCaption({ turnId: 'turn-host-seg', segmentId: 'seg-2', text: 'PartTwo', isEnded: false });
  assert.equal(h.I.state.compactCaption.text, 'PartOne PartTwo');
  assert.equal(h.I.state.compactCaption.segments.length, 2);

  // turn-ending marks isEnded=true, isTurnEnded=false; turn-end marks isTurnEnded=true without duplicating joined text
  h.host.setCompactCaption(Object.assign({}, h.I.state.compactCaption, { isEnded: true, isTurnEnded: false }));
  assert.equal(h.I.state.compactCaption.text, 'PartOne PartTwo');
  assert.equal(h.I.state.compactCaption.isEnded, true);
  assert.equal(h.I.state.compactCaption.isTurnEnded, false);

  h.host.setCompactCaption(Object.assign({}, h.I.state.compactCaption, { isEnded: true, isTurnEnded: true }));
  assert.equal(h.I.state.compactCaption.text, 'PartOne PartTwo');
  assert.equal(h.I.state.compactCaption.isEnded, true);
  assert.equal(h.I.state.compactCaption.isTurnEnded, true);
  assert.equal(h.I.state.compactCaption.segments.length, 2);

  // getCompactCaption exposes a cloned multi-segment slice for switch snapshot/rollback
  const capSnap = h.host.getCompactCaption();
  assert.equal(capSnap.turnId, 'turn-host-seg');
  assert.equal(capSnap.text, 'PartOne PartTwo');
  assert.equal(capSnap.isEnded, true);
  assert.equal(capSnap.isTurnEnded, true);
  assert.equal(capSnap.segments.length, 2);
  capSnap.segments.push({ segmentId: 'mutated', text: 'mutated' });
  assert.equal(h.host.getCompactCaption().segments.length, 2, 'getCompactCaption must return a detached clone');

  // Clearing caption resets both host state and store slice cleanly
  h.host.setCompactCaption(null);
  assert.equal(h.I.state.compactCaption, null);
  assert.equal(h.host.getCompactCaption(), null);
  assert.equal(store.getSnapshot().caption, null);
});

test('CR #1 & #2 host bridge: exact-text segment updates accumulate cleanly and resize-drag listeners forward turnLifecycle to store', () => {
  const h = createHostHarness({ storeMode: 'store', withAdapter: false });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  // 1) CR #2 host mirror: repeated segment text (s1='Hello', s2='Hello', s2='Hello Hello') must not be dropped
  h.host.setCompactCaption({ turnId: 'turn-dup-host', segmentId: 's1', text: 'Hello', isEnded: false });
  h.host.setCompactCaption({ turnId: 'turn-dup-host', segmentId: 's2', text: 'Hello', isEnded: false });
  assert.equal(h.I.state.compactCaption.text, 'Hello Hello');
  h.host.setCompactCaption({ turnId: 'turn-dup-host', segmentId: 's2', text: 'Hello Hello', isEnded: false });
  assert.equal(h.I.state.compactCaption.text, 'Hello Hello Hello');
  assert.equal(h.I.state.compactCaption.segments.length, 2);
  // Explicit settlementOnly updates end flags without modifying segments
  h.host.setCompactCaption({
    turnId: 'turn-dup-host',
    segmentId: 's2',
    text: 'Hello Hello',
    isEnded: true,
    isTurnEnded: false,
    settlementOnly: true,
  });
  assert.equal(h.I.state.compactCaption.text, 'Hello Hello Hello');
  assert.equal(h.I.state.compactCaption.isEnded, true);
  assert.equal(h.I.state.compactCaption.isTurnEnded, false);

  // 2) CR #1 host turnLifecycle bridge: execute real turn/game listeners from resize-drag-and-api.js
  const startAnchor = "        window.addEventListener('neko-assistant-turn-start', function (event";
  const endAnchor = "        // Refresh option list whenever an ordinary assistant turn finishes streaming.";
  const sliceStart = RESIZE_SRC.indexOf(startAnchor);
  const sliceEnd = RESIZE_SRC.indexOf(endAnchor, sliceStart);
  assert.ok(sliceStart >= 0 && sliceEnd > sliceStart, 'failed to slice resize-drag-and-api turn/game listeners');
  const listenerSlice = RESIZE_SRC.slice(sliceStart, sliceEnd);

  runHostListener(
    transpileTsSource(`(function () { ${listenerSlice} window.addEventListener('neko-assistant-turn-end', function (e) { markHostCompactCaptionEnded(e, true); }); })()`, 'resize-drag-and-api.ts', { repoRoot: ROOT }),
    {
      window: h.window,
      I: h.I,
      Date,
      Object,
      String,
      Boolean,
      Array,
    },
  );

  // Start mirrored minigame turn -> pushes turnLifecycle to store
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: {
      turnId: 'turn-bridge-game-1',
      meta: { source: 'game_llm', mirror: { session_id: 'sess-bridge-1' } },
    },
  });
  assert.deepEqual({ ...store.getSnapshot().turnLifecycle }, {
    turnId: 'turn-bridge-game-1',
    acceptStreaming: true,
    turnEnded: false,
  });

  // Turn ending -> acceptStreaming=false, turnEnded=false
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-ending',
    detail: { turnId: 'turn-bridge-game-1' },
  });
  assert.deepEqual({ ...store.getSnapshot().turnLifecycle }, {
    turnId: 'turn-bridge-game-1',
    acceptStreaming: false,
    turnEnded: false,
  });

  // Turn end -> turnEnded=true
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-end',
    detail: { turnId: 'turn-bridge-game-1' },
  });
  assert.deepEqual({ ...store.getSnapshot().turnLifecycle }, {
    turnId: 'turn-bridge-game-1',
    acceptStreaming: false,
    turnEnded: true,
  });

  // Game window closes -> clears caption and emits gameClosed=true turnLifecycle to store
  h.host.setCompactCaption({ turnId: 'turn-bridge-game-1', segmentId: 'g1', text: '落子完成', isEnded: false });
  h.window.dispatchEvent({
    type: 'neko-game-window-state-change',
    detail: { action: 'closed', sessionId: 'sess-bridge-1', gameType: 'gomoku' },
  });
  assert.equal(store.getSnapshot().caption, null);
  assert.deepEqual({ ...store.getSnapshot().turnLifecycle }, {
    turnId: 'game-closed:sess-bridge-1',
    acceptStreaming: false,
    turnEnded: true,
    gameClosed: true,
  });

  // clearMessages resets store turnLifecycle to null
  h.host.clearMessages();
  assert.equal(store.getSnapshot().turnLifecycle, null);
});

test('CR Arch #2: GalGame options fetch re-verifies terminal control at submit time (blocks readonly handover during async wait)', async () => {
  const fetchUrls = [];
  let isReadonly = false;
  const h = createHostHarness({
    storeMode: 'store',
    withAdapter: true,
    fetchImpl: async (url) => {
      fetchUrls.push(url);
      return { ok: true, json: async () => ({ options: ['选项A', '选项B'] }) };
    },
  });
  h.window.nekoTerminalControl = {
    isReadonly: () => isReadonly,
  };
  assert.equal(h.I.mountWindow(), true);
  h.overlayEl.hidden = false;
  h.I.state.galgameModeEnabled = true;

  const pipeline = h.window.AssistantTurnPipeline;

  // 1) Direct call when readonly -> blocked before hitting /api/galgame/options
  h.host.appendMessage({
    id: 'msg-gal-readonly-1',
    role: 'assistant',
    turnId: 'turn-gal-ro-1',
    blocks: [{ type: 'text', text: '今天想去哪里逛逛？' }],
    status: 'sent',
  });
  isReadonly = true;
  h.I.fetchGalgameOptionsForLatestTurn();
  await flushMicrotasks();
  assert.equal(fetchUrls.length, 0, 'readonly terminal must never call /api/galgame/options');

  // 2) Rollback scheduled while controller, then terminal becomes readonly BEFORE bubbles drain -> must block submit
  isReadonly = false;
  h.I.state.galgameOptionsLoading = true;
  const snap = h.host.captureSwitchSnapshot();
  h.host.clearMessages();

  pipeline.beginTurn({ turnId: 'turn-gal-ro-1' });
  h.window._assistantReplyQueue.push({ text: '等待气泡刷出...', turnId: 'turn-gal-ro-1' });
  pipeline.sealTurnEnd('turn-gal-ro-1');
  h.host.restoreSwitchSnapshot(snap, { rescheduleGalgame: true });
  await flushMicrotasks();
  assert.equal(fetchUrls.length, 0, 'fetch should wait for queued bubbles first');

  // Handover happens mid-wait: this terminal loses control
  isReadonly = true;
  pipeline.flushNow();
  await flushMicrotasks();
  assert.equal(
    fetchUrls.length,
    0,
    'terminal that became readonly while waiting for bubbles to flush must NOT submit /api/galgame/options',
  );

  // 3) Control test: when terminal stays controller through bubble drain, /api/galgame/options IS submitted
  isReadonly = false;
  h.host.clearMessages();
  pipeline.beginTurn({ turnId: 'turn-gal-ro-1' });
  h.window._assistantReplyQueue.push({ text: '等待气泡刷出...', turnId: 'turn-gal-ro-1' });
  pipeline.sealTurnEnd('turn-gal-ro-1');
  h.host.restoreSwitchSnapshot(snap, { rescheduleGalgame: true });
  await flushMicrotasks();
  pipeline.flushNow();
  await flushMicrotasks();
  assert.equal(fetchUrls.length, 1, 'controller terminal must submit /api/galgame/options after bubbles flush');
  assert.equal(fetchUrls[0], '/api/galgame/options');
});

test('adv-desktop P2 #3 & replay bridge: switch rollback preserves store turnLifecycle (pre-switch and mid-switch) and replay end flags', () => {
  const h = createHostHarness({ storeMode: 'store', withAdapter: false });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  // 1) Pre-switch gameClosed turnLifecycle is captured and restored across clearMessages -> restoreSwitchSnapshot
  h.host.appendMessage({
    id: 'msg-game-closed-1',
    role: 'assistant',
    turnId: 'turn-game-closed-1',
    blocks: [{ type: 'text', text: '小游戏里的旧台词' }],
    status: 'sent',
  });
  h.host.setTurnLifecycle({
    turnId: 'game-closed:g1',
    acceptStreaming: false,
    turnEnded: true,
    gameClosed: true,
  });
  assert.deepEqual({ ...store.getSnapshot().turnLifecycle }, {
    turnId: 'game-closed:g1',
    acceptStreaming: false,
    turnEnded: true,
    gameClosed: true,
  });

  const snap1 = h.host.captureSwitchSnapshot();
  h.host.clearMessages();
  assert.equal(h.I.state.turnLifecycle, null);
  assert.equal(store.getSnapshot().turnLifecycle, null);

  h.host.restoreSwitchSnapshot(snap1, { rescheduleGalgame: false });
  assert.deepEqual({ ...h.I.state.turnLifecycle }, {
    turnId: 'game-closed:g1',
    acceptStreaming: false,
    turnEnded: true,
    gameClosed: true,
  }, 'rollback must restore host turnLifecycle');
  assert.deepEqual({ ...store.getSnapshot().turnLifecycle }, {
    turnId: 'game-closed:g1',
    acceptStreaming: false,
    turnEnded: true,
    gameClosed: true,
  }, 'rollback must sync restored turnLifecycle back to ChatStore');

  // 2) Mid-switch turnLifecycle arriving after clearMessages survives restoreSwitchSnapshot even when message list is empty
  h.host.clearMessages();
  const emptySnap = h.host.captureSwitchSnapshot();
  h.host.clearMessages();
  h.host.setTurnLifecycle({
    turnId: 'game-closed:mid-switch',
    acceptStreaming: false,
    turnEnded: true,
    gameClosed: true,
  });
  h.host.restoreSwitchSnapshot(emptySnap, { rescheduleGalgame: false });
  assert.deepEqual({ ...h.I.state.turnLifecycle }, {
    turnId: 'game-closed:mid-switch',
    acceptStreaming: false,
    turnEnded: true,
    gameClosed: true,
  }, 'restoreSwitchSnapshot with empty messages must not clobber mid-switch turnLifecycle');
  assert.deepEqual({ ...store.getSnapshot().turnLifecycle }, {
    turnId: 'game-closed:mid-switch',
    acceptStreaming: false,
    turnEnded: true,
    gameClosed: true,
  });

  // 3) resize-drag-and-api non-__syncedToStore caption bridge preserves end flags only when __replay === true
  const capStartAnchor = "        window.addEventListener('neko-compact-caption-update', function (event";
  const capEndAnchor = "        window.addEventListener('neko-assistant-turn-start', function (event";
  const capStart = RESIZE_SRC.indexOf(capStartAnchor);
  const capEnd = RESIZE_SRC.indexOf(capEndAnchor, capStart);
  assert.ok(capStart >= 0 && capEnd > capStart, 'failed to slice resize-drag caption update listener');
  const capBridgeSlice = RESIZE_SRC.slice(capStart, capEnd);

  runHostListener(
    transpileTsSource(`(function () { ${capBridgeSlice} })()`, 'resize-drag-and-api.ts', { repoRoot: ROOT }),
    { window: h.window, I: h.I, String },
  );

  // Normal non-replay event forces isEnded=false
  h.window.dispatchEvent({
    type: 'neko-compact-caption-update',
    detail: { turnId: 'turn-bridge-cap', segmentId: 'seg-1', text: '流式文本', isEnded: true, isTurnEnded: true },
  });
  assert.equal(h.I.state.compactCaption.isEnded, false);
  assert.equal(h.I.state.compactCaption.isTurnEnded, false);

  // Replay event preserves isEnded/isTurnEnded
  h.window.dispatchEvent({
    type: 'neko-compact-caption-update',
    detail: { turnId: 'turn-bridge-cap', segmentId: 'seg-1', text: '流式文本', __replay: true, isEnded: true, isTurnEnded: true },
  });
  assert.equal(h.I.state.compactCaption.isEnded, true);
  assert.equal(h.I.state.compactCaption.isTurnEnded, true);
});

test('R4 Arch Finding & pc=4958882766: host restoreSwitchSnapshot blocks GalGame reschedule on incomplete/streaming assistant turns and honors restoreTurnLifecycle:false', async () => {
  const h = createHostHarness();
  let refetchCalls = 0;
  h.I.refetchGalgameOptionsAfterOpen = () => {
    refetchCalls += 1;
  };
  h.overlayEl.hidden = false;
  h.I.state.galgameModeEnabled = true;

  // Case A: latest assistant bubble is still status='streaming' -> MUST NOT reschedule GalGame
  h.host.appendMessage({
    id: 'msg-streaming-1',
    role: 'assistant',
    turnId: 'turn-streaming-a',
    blocks: [{ type: 'text', text: '半截回复…' }],
    status: 'streaming',
  });
  const streamingSnap = h.host.captureSwitchSnapshot();
  assert.equal(streamingSnap.hadIncompleteAssistantTurn, true);
  assert.equal(streamingSnap.hadCompletedAssistantTurnInMessages, false);
  h.host.clearMessages();
  h.host.restoreSwitchSnapshot(streamingSnap, { rescheduleGalgame: true });
  await flushMicrotasks();
  assert.equal(h.host.getState().messages.length, 1, 'history bubble must still restore');
  assert.equal(refetchCalls, 0, 'streaming assistant bubble must NOT trigger GalGame reschedule');

  // Case B: bubble status='sent' but turnLifecycle still acceptStreaming=true, turnEnded=false -> MUST NOT reschedule
  h.host.clearMessages();
  h.host.appendMessage({
    id: 'msg-mid-turn-1',
    role: 'assistant',
    turnId: 'turn-mid-b',
    blocks: [{ type: 'text', text: '第一段' }],
    status: 'sent',
  });
  h.host.setTurnLifecycle({ turnId: 'turn-mid-b', acceptStreaming: true, turnEnded: false });
  const midTurnSnap = h.host.captureSwitchSnapshot();
  assert.equal(midTurnSnap.hadIncompleteAssistantTurn, true);
  h.host.clearMessages();
  h.host.restoreSwitchSnapshot(midTurnSnap, { rescheduleGalgame: true });
  await flushMicrotasks();
  assert.equal(refetchCalls, 0, 'unended turnLifecycle must NOT trigger GalGame reschedule');

  // Case B2: restoreTurnLifecycle:false restores messages without resurrecting snapshot.turnLifecycle
  h.host.clearMessages();
  assert.equal(h.I.state.turnLifecycle, null);
  h.host.restoreSwitchSnapshot(midTurnSnap, { rescheduleGalgame: false, restoreTurnLifecycle: false });
  assert.equal(h.host.getState().messages.length, 1, 'messages must still restore when restoreTurnLifecycle=false');
  assert.equal(h.I.state.turnLifecycle, null, 'restoreTurnLifecycle=false must keep turnLifecycle null');

  // Case C: pipeline getSnapshot() reports unsealed turn -> MUST NOT reschedule GalGame
  h.host.clearMessages();
  h.host.setTurnLifecycle(null);
  h.host.appendMessage({
    id: 'msg-unsealed-pipe-1',
    role: 'assistant',
    turnId: 'turn-unsealed-c',
    blocks: [{ type: 'text', text: '未封口回复' }],
    status: 'sent',
  });
  h.window.AssistantTurnPipeline = {
    getSnapshot: () => ({ turnId: 'turn-unsealed-c', endSealed: false }),
  };
  const unsealedPipeSnap = h.host.captureSwitchSnapshot();
  assert.equal(unsealedPipeSnap.hadIncompleteAssistantTurn, true);
  h.host.clearMessages();
  h.host.restoreSwitchSnapshot(unsealedPipeSnap, { rescheduleGalgame: true });
  await flushMicrotasks();
  assert.equal(refetchCalls, 0, 'unsealed AssistantTurnPipeline turn must NOT trigger GalGame reschedule');

  // Case D: completed assistant turn (status='sent', turnEnded=true, endSealed=true) -> DOES reschedule GalGame
  h.host.clearMessages();
  h.host.appendMessage({
    id: 'msg-done-1',
    role: 'assistant',
    turnId: 'turn-done-d',
    blocks: [{ type: 'text', text: '完整回复！' }],
    status: 'sent',
  });
  h.host.setTurnLifecycle({ turnId: 'turn-done-d', acceptStreaming: false, turnEnded: true });
  h.window.AssistantTurnPipeline = {
    getSnapshot: () => ({ turnId: 'turn-done-d', endSealed: true }),
  };
  const completedSnap = h.host.captureSwitchSnapshot();
  assert.equal(completedSnap.hadIncompleteAssistantTurn, false);
  assert.equal(completedSnap.hadCompletedAssistantTurnInMessages, true);
  h.host.clearMessages();
  h.host.restoreSwitchSnapshot(completedSnap, { rescheduleGalgame: true });
  await flushMicrotasks();
  assert.equal(refetchCalls, 1, 'completed assistant turn must reschedule GalGame cleanly');
});

test('reopening ordinary chat refetches options, but practice blocks even a pending refetch', async () => {
  const { I, domById, rootEl } = createHostHarness({ withDock: true });
  const id = 'react-chat-window-root';
  I.state.galgameModeEnabled = true;
  I.getOverlay = () => ({ hidden: false });
  let fetches = 0;
  I.fetchPendingIcebreakerGalgameHandoffOrLatest = () => { fetches++; };
  domById.delete(id);
  I.refetchGalgameOptionsAfterOpen();
  await flushMicrotasks();
  assert.equal(fetches, 1, 'ordinary host can refetch before mounting');

  I.refetchGalgameOptionsAfterOpen();
  domById.set(id, { hasAttribute: key => key === 'data-yui15-practice' });
  await flushMicrotasks();
  assert.equal(fetches, 1, 'practice started while the assistant bubbles were draining');

  I.refetchGalgameOptionsAfterOpen();
  domById.set(id, rootEl);
  await flushMicrotasks();
  assert.equal(fetches, 1, 'a practice open must not enqueue an ordinary refetch');
  I.refetchGalgameOptionsAfterOpen();
  await flushMicrotasks();
  assert.equal(fetches, 2, 'ordinary chat can refetch again after practice');
});

test('Codex P2 pc=4959672615: terminal response_discarded settles host turnLifecycle so refetchGalgameOptionsAfterOpen unblocks while will_retry preserves in-flight state', async () => {
  const MINIMIZE_SRC = readMigratedPartSource(
    'static/app/app-react-chat-window/minimize-and-idle-dock.js',
    { repoRoot: ROOT },
  );
  const WEBSOCKET_SRC = readWebSocketSource();

  const h = createHostHarness({ storeMode: 'store', withAdapter: true });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];
  const pipeline = h.window.AssistantTurnPipeline;

  // Wire real turn/cancel listeners from resize-drag-and-api.js
  const startAnchor = "        window.addEventListener('neko-assistant-turn-start', function (event";
  const endAnchor = "        // Refresh option list whenever an ordinary assistant turn finishes streaming.";
  const sliceStart = RESIZE_SRC.indexOf(startAnchor);
  const sliceEnd = RESIZE_SRC.indexOf(endAnchor, sliceStart);
  assert.ok(sliceStart >= 0 && sliceEnd > sliceStart, 'failed to slice resize-drag-and-api turn listeners');
  runHostListener(
    transpileTsSource(`(function () { ${RESIZE_SRC.slice(sliceStart, sliceEnd)} })()`, 'resize-drag-and-api.ts', { repoRoot: ROOT }),
    {
      window: h.window,
      I: h.I,
      Date,
      Object,
      String,
      Boolean,
      Array,
    },
  );

  // Wire real refetchGalgameOptionsAfterOpen from minimize-and-idle-dock.js
  const refetchAnchor = '    function refetchGalgameOptionsAfterOpen() {';
  const refetchEndAnchor = '    I.refetchGalgameOptionsAfterOpen = refetchGalgameOptionsAfterOpen;';
  const refetchStart = MINIMIZE_SRC.indexOf(refetchAnchor);
  const refetchEnd = MINIMIZE_SRC.indexOf(refetchEndAnchor, refetchStart);
  assert.ok(refetchStart >= 0 && refetchEnd > refetchStart, 'failed to slice refetchGalgameOptionsAfterOpen');
  let galgameFetches = 0;
  h.I.state.galgameModeEnabled = true;
  h.I.getOverlay = () => ({ hidden: false });
  h.I.fetchPendingIcebreakerGalgameHandoffOrLatest = () => {
    galgameFetches += 1;
  };
  runHostListener(
    transpileTsSource(`(function () { ${MINIMIZE_SRC.slice(refetchStart, refetchEnd + refetchEndAnchor.length)} })()`, 'minimize-and-idle-dock.ts', { repoRoot: ROOT }),
    { I: h.I, window: h.window },
  );

  // Extract real response_discarded handler through production discardCurrentTurn() cleanup
  const discardAnchor = '            if (!response.will_retry) {';
  const discardEndAnchor = '            window.assistantReplyCurrentTurnId = null;';
  const discardStart = WEBSOCKET_SRC.indexOf(discardAnchor);
  const discardEnd = WEBSOCKET_SRC.indexOf(discardEndAnchor, discardStart);
  assert.ok(discardStart >= 0 && discardEnd > discardStart, 'failed to slice response_discarded cleanup block');
  const discardDispatchSlice = WEBSOCKET_SRC.slice(discardStart, discardEnd + discardEndAnchor.length);

  function runRealResponseDiscarded(wsState, response) {
    vm.runInNewContext(
      `(function () {
          var _thisSocket = S.socket || null;
          function normalizeAssistantTurnId(v) { return (v === undefined || v === null) ? '' : String(v).trim(); }
          function resolveAssistantRequestId(reqId) { return reqId || ''; }
          function emitAssistantSpeechCancel(src) {
              var turnId = S.assistantTurnId || S.assistantPendingTurnServerId || S.assistantSpeechActiveTurnId || S.assistantTurnCompletedId || null;
              S.assistantSpeechActiveTurnId = null;
              window.dispatchEvent(new CustomEvent('neko-assistant-speech-cancel', {
                  detail: { turnId: turnId, source: src }
              }));
          }
          function clearPendingAssistantTurnStart() {
              S.assistantPendingTurnServerId = null;
              S.assistantTurnAwaitingBubble = false;
              S.pendingTextTurnSubmitAt = 0;
          }
          function clearPendingPartialPolicyStatus() {}
          ${discardDispatchSlice}
      })()`,
      {
        S: wsState,
        response,
        window: h.window,
        console: { log() {}, warn() {} },
        Date,
        CustomEvent: function CustomEvent(type, init) {
          return { type, detail: init ? init.detail : null };
        },
        String,
      },
    );
  }

  // Seed a prior completed assistant turn so reopening chat can refetch GalGame options once idle
  h.host.appendMessage({
    id: 'msg-prev-done',
    role: 'assistant',
    turnId: 'turn-prev-done',
    blocks: [{ type: 'text', text: '上一轮完整回复。' }],
    status: 'sent',
  });

  // 1) Terminal response_discarded (will_retry=false) after first visible chunk
  const wsState = {
    assistantTurnId: 'turn-discarded-1',
    assistantPendingTurnServerId: null,
    assistantSpeechActiveTurnId: null,
    assistantTurnCompletedId: 'turn-prev-done',
  };
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-discarded-1', meta: { source: 'chat' } },
  });
  pipeline.beginTurn({ turnId: 'turn-discarded-1' });
  h.window.appendMessage('部分输出被安全策略拦截', 'assistant', true, { turn_id: 'turn-discarded-1' });
  pipeline.flushNow();
  assert.equal(h.I.isLiveAssistantTurnInProgress(), true);
  assert.equal(store.getSnapshot().turnLifecycle.acceptStreaming, true);

  runRealResponseDiscarded(wsState, {
    type: 'response_discarded',
    reason: 'safety_reject',
    will_retry: false,
    request_id: 'req-1',
  });

  assert.equal(h.I.state.turnLifecycle, null, 'terminal discard must clear active host turnLifecycle');
  assert.equal(store.getSnapshot().turnLifecycle, null, 'terminal discard must clear ChatStore turnLifecycle');
  assert.equal(pipeline.getSnapshot().turnId, null, 'production discardCurrentTurn must clear pipeline turnId');
  assert.equal(pipeline.isInFlight(), false, 'production discardCurrentTurn must leave pipeline idle');
  assert.equal(pipeline.getActiveBubble(), null, 'production discardCurrentTurn must clear activeBubble');
  assert.equal(wsState.assistantTurnSettledId, 'turn-discarded-1', 'terminal discard must record settled turnId');
  assert.equal(h.I.isLiveAssistantTurnInProgress(), false, 'predicate must return false once discarded turn is cleared');

  h.I.refetchGalgameOptionsAfterOpen();
  await flushMicrotasks();
  assert.equal(galgameFetches, 1, 'reopening chat after terminal discard must refetch GalGame options');

  // 2) Retryable response_discarded (will_retry=true) MUST preserve in-flight turnLifecycle and keep GalGame blocked
  wsState.assistantTurnId = 'turn-retry-1';
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-retry-1', meta: { source: 'chat' } },
  });
  pipeline.beginTurn({ turnId: 'turn-retry-1' });
  h.window.appendMessage('重试前输出', 'assistant', true, { turn_id: 'turn-retry-1' });
  pipeline.flushNow();

  runRealResponseDiscarded(wsState, {
    type: 'response_discarded',
    reason: 'length_retry',
    will_retry: true,
    request_id: 'req-2',
  });

  assert.deepEqual(
    { ...h.I.state.turnLifecycle },
    { turnId: 'turn-retry-1', acceptStreaming: true, turnEnded: false },
    'will_retry=true must preserve active turnLifecycle',
  );
  assert.equal(h.I.isLiveAssistantTurnInProgress(), true, 'will_retry=true must remain in-progress');

  h.I.refetchGalgameOptionsAfterOpen();
  await flushMicrotasks();
  assert.equal(galgameFetches, 1, 'reopening chat during retry must NOT trigger premature GalGame fetch');

  // 3) Retry then fails terminally BEFORE first visible chunk (wsState.assistantTurnId is null,
  //    while stale wsState.assistantTurnCompletedId is still 'turn-prev-done') -> MUST STILL clear turnLifecycle!
  runRealResponseDiscarded(wsState, {
    type: 'response_discarded',
    reason: 'retry_exhausted',
    will_retry: false,
    request_id: 'req-2',
  });
  assert.equal(h.I.state.turnLifecycle, null, 'terminal discard after retry must not bind stale assistantTurnCompletedId');
  assert.equal(store.getSnapshot().turnLifecycle, null, 'terminal discard after retry must clear ChatStore turnLifecycle');
  assert.equal(pipeline.getSnapshot().turnId, null, 'terminal discard after retry must leave pipeline turnId null');
  assert.equal(pipeline.isInFlight(), false, 'terminal discard after retry must leave pipeline idle');
  assert.equal(h.I.isLiveAssistantTurnInProgress(), false);
  h.I.refetchGalgameOptionsAfterOpen();
  await flushMicrotasks();
  assert.equal(galgameFetches, 2, 'reopening chat after retry exhaustion must refetch GalGame options');

  // 4) Stale cancel for an older turnId must NOT clobber a newer active turn, nor disturb ended/gameClosed lifecycles
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-new-active', meta: { source: 'chat' } },
  });
  h.window.dispatchEvent({
    type: 'neko:assistant-response-cancelled',
    detail: { turnId: 'turn-old-stale', reason: 'stale' },
  });
  assert.equal(h.I.state.turnLifecycle.turnId, 'turn-new-active', 'mismatched cancelled turnId must not clobber newer active turn');

  // character_switch speech-cancel must NOT clear active turnLifecycle (preserves early switch rollback)
  h.window.dispatchEvent({
    type: 'neko-assistant-speech-cancel',
    detail: { turnId: 'turn-new-active', source: 'character_switch' },
  });
  assert.equal(h.I.state.turnLifecycle.turnId, 'turn-new-active', 'character_switch cancel must preserve turnLifecycle for rollback');

  // user_activity speech-cancel & websocket-disconnected DO clear stuck active turnLifecycle
  h.window.dispatchEvent({
    type: 'neko-assistant-speech-cancel',
    detail: { turnId: 'turn-new-active', source: 'user_activity' },
  });
  assert.equal(h.I.state.turnLifecycle, null, 'user_activity cancel must clear active turnLifecycle');

  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-disconnect-1', meta: { source: 'chat' } },
  });
  h.window.dispatchEvent({
    type: 'neko:websocket-disconnected',
    detail: { turnId: 'turn-disconnect-1', source: 'socket_close' },
  });
  assert.equal(h.I.state.turnLifecycle, null, 'websocket disconnect must clear active turnLifecycle');

  // Already-settled gameClosed turnLifecycle must remain untouched by terminal cancel events
  // AND by late neko-assistant-turn-start frames carrying that closed game session's metadata.
  h.window.dispatchEvent({
    type: 'neko-game-window-state-change',
    detail: { action: 'opened', sessionId: 'sess-1', gameType: 'soccer' },
  });
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-game-1', meta: { source: 'game_route', mirror: { session_id: 'sess-1' } } },
  });
  h.window.dispatchEvent({
    type: 'neko-game-window-state-change',
    detail: { action: 'closed', sessionId: 'sess-1', gameType: 'soccer' },
  });
  assert.equal(h.I.state.turnLifecycle.gameClosed, true, 'game close must settle turnLifecycle');
  h.window.dispatchEvent({
    type: 'neko:assistant-response-cancelled',
    detail: { reason: 'late' },
  });
  assert.equal(h.I.state.turnLifecycle.gameClosed, true, 'settled turnLifecycle must not be cleared');
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-game-1-late', meta: { source: 'game_route', mirror: { session_id: 'sess-1' } } },
  });
  assert.equal(h.I.state.turnLifecycle.gameClosed, true, 'late closed-game turn-start must not clobber gameClosed lifecycle');
  assert.equal(h.I.state._compactCaptionGameSessionId, '', 'late closed-game turn-start must not rebind closed session');
});

test('adv-frontend-2 R6 P1 & P2: rollback with restoreTurnLifecycle:false settles orphaned streaming bubbles and socket_close settles live streaming bubbles', async () => {
  const MINIMIZE_SRC = readMigratedPartSource(
    'static/app/app-react-chat-window/minimize-and-idle-dock.js',
    { repoRoot: ROOT },
  );
  const WEBSOCKET_SRC = readWebSocketSource();

  const h = createHostHarness({ storeMode: 'store', withAdapter: true });
  assert.equal(h.I.mountWindow(), true);
  const pipeline = h.window.AssistantTurnPipeline;

  // Wire real turn/cancel listeners from resize-drag-and-api.js
  const startAnchor = "        window.addEventListener('neko-assistant-turn-start', function (event";
  const endAnchor = "        // Refresh option list whenever an ordinary assistant turn finishes streaming.";
  const sliceStart = RESIZE_SRC.indexOf(startAnchor);
  const sliceEnd = RESIZE_SRC.indexOf(endAnchor, sliceStart);
  assert.ok(sliceStart >= 0 && sliceEnd > sliceStart);
  runHostListener(
    transpileTsSource(`(function () { ${RESIZE_SRC.slice(sliceStart, sliceEnd)} })()`, 'resize-drag-and-api.ts', { repoRoot: ROOT }),
    { window: h.window, I: h.I, Date, Object, String, Boolean, Array },
  );

  // Wire real refetchGalgameOptionsAfterOpen from minimize-and-idle-dock.js
  const refetchAnchor = '    function refetchGalgameOptionsAfterOpen() {';
  const refetchEndAnchor = '    I.refetchGalgameOptionsAfterOpen = refetchGalgameOptionsAfterOpen;';
  const refetchStart = MINIMIZE_SRC.indexOf(refetchAnchor);
  const refetchEnd = MINIMIZE_SRC.indexOf(refetchEndAnchor, refetchStart);
  assert.ok(refetchStart >= 0 && refetchEnd > refetchStart);
  let galgameFetches = 0;
  h.I.state.galgameModeEnabled = true;
  h.I.getOverlay = () => ({ hidden: false });
  h.I.fetchPendingIcebreakerGalgameHandoffOrLatest = () => {
    galgameFetches += 1;
  };
  runHostListener(
    transpileTsSource(`(function () { ${MINIMIZE_SRC.slice(refetchStart, refetchEnd + refetchEndAnchor.length)} })()`, 'minimize-and-idle-dock.ts', { repoRoot: ROOT }),
    { I: h.I, window: h.window },
  );

  // --- P1: restoreSwitchSnapshot with restoreTurnLifecycle:false settles streaming snapshot bubbles ---
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-p1-stream', meta: { source: 'chat' } },
  });
  h.host.appendMessage({
    id: 'msg-p1-stream',
    role: 'assistant',
    turnId: 'turn-p1-stream',
    blocks: [{ type: 'text', text: '正在输出中的回复' }],
    status: 'streaming',
  });
  const snapP1 = h.host.captureSwitchSnapshot();
  assert.equal(snapP1.messages[0].status, 'streaming');

  // Rollback after retired WS dropped turn_end (or closed old WS): pipeline is reset & restoreTurnLifecycle=false
  h.host.clearMessages();
  pipeline.reset('character-switch');
  h.host.restoreSwitchSnapshot(snapP1, { rescheduleGalgame: false, restoreTurnLifecycle: false });

  const restoredMsgs = h.host.getState().messages;
  assert.equal(restoredMsgs.length, 1);
  assert.equal(restoredMsgs[0].status, 'sent', 'P1: orphaned snapshot streaming bubble must settle to sent');
  assert.equal(h.I.state.turnLifecycle, null);
  assert.equal(h.I.isLiveAssistantTurnInProgress(), false, 'P1: isLiveAssistantTurnInProgress must unblock');
  assert.equal(h.I.isLiveAssistantTurnComplete(), true, 'P1: isLiveAssistantTurnComplete must return true');
  galgameFetches = 0;
  h.I.refetchGalgameOptionsAfterOpen();
  await flushMicrotasks();
  assert.equal(galgameFetches, 1, 'P1: reopening chat must unblock GalGame refetch');

  // Control: when restoreTurnLifecycle !== false and no newer live messages exist, streaming status stays intact
  h.host.clearMessages();
  h.host.restoreSwitchSnapshot(snapP1, { rescheduleGalgame: false, restoreTurnLifecycle: true });
  assert.equal(h.host.getState().messages[0].status, 'streaming', 'live-restorable rollback must keep streaming status');
  assert.equal(h.I.isLiveAssistantTurnInProgress(), true);

  // When a newer live post-clear message already exists, snapshot streaming bubble settles while post-clear stays streaming
  h.host.clearMessages();
  h.host.appendMessage({
    id: 'msg-p1-post-clear',
    role: 'assistant',
    turnId: 'turn-p1-new',
    blocks: [{ type: 'text', text: '新轮次流式回复' }],
    status: 'streaming',
  });
  h.host.restoreSwitchSnapshot(snapP1, { rescheduleGalgame: false, restoreTurnLifecycle: true });
  const merged = h.host.getState().messages;
  assert.equal(merged.find((m) => m.id === 'msg-p1-stream').status, 'sent', 'superseded snapshot bubble must settle');
  assert.equal(merged.find((m) => m.id === 'msg-p1-post-clear').status, 'streaming', 'live post-clear bubble must stay streaming');

  // --- P2: socket_close mid-stream settles AssistantTurnPipeline streaming bubbles without poisoning reconnect ---
  h.host.clearMessages();
  pipeline.reset('test-p2');
  const wsState = {
    assistantTurnId: 'turn-p2-disconnect',
    assistantPendingTurnServerId: 'turn-p2-disconnect',
    assistantSpeechActiveTurnId: 'turn-p2-disconnect',
    assistantTurnRequestId: 'req-p2',
    assistantTurnAwaitingBubble: false,
    suppressAssistantStreamUntilNextSession: false,
    incomingAudioEpoch: 0,
    incomingAudioBlobQueue: [],
    pendingAudioChunkMetaQueue: [],
  };
  h.window.appState = wsState;
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-p2-disconnect', meta: { source: 'chat' } },
  });
  pipeline.beginTurn({ turnId: 'turn-p2-disconnect' });
  h.window.appendMessage('## 断连前正在流式输出的回复\n- 第一条', 'assistant', true, { turn_id: 'turn-p2-disconnect' });
  await flushMicrotasks();
  assert.equal(h.host.getState().messages.length, 1);
  assert.equal(h.host.getState().messages[0].status, 'streaming', 'precondition: live bubble is streaming');
  assert.equal(h.I.isLiveAssistantTurnInProgress(), true);

  // Slice real clearAssistantLifecycleOnDisconnect + S.socket.onclose from app-websocket.js
  const discAnchor = '    function clearAssistantLifecycleOnDisconnect(source) {';
  const discEndAnchor = '    function stopAssistantTextOutputOnSessionEnd(source) {';
  const discStart = WEBSOCKET_SRC.indexOf(discAnchor);
  const discEnd = WEBSOCKET_SRC.indexOf(discEndAnchor, discStart);
  assert.ok(discStart >= 0 && discEnd > discStart, 'failed to slice clearAssistantLifecycleOnDisconnect');
  const discSlice = WEBSOCKET_SRC.slice(discStart, discEnd);
  const oncloseAnchor = '        S.socket.onclose = function (';
  const oncloseEndAnchor = '\n        };';
  const oncloseStart = WEBSOCKET_SRC.indexOf(oncloseAnchor);
  const oncloseEnd = WEBSOCKET_SRC.indexOf(oncloseEndAnchor, oncloseStart);
  assert.ok(oncloseStart >= 0 && oncloseEnd > oncloseStart, 'failed to slice S.socket.onclose');
  const oncloseSlice = WEBSOCKET_SRC.slice(oncloseStart, oncloseEnd + oncloseEndAnchor.length);
  let lifeResets = 0;
  wsState.socket = {};
  if (typeof h.window.t !== 'function') h.window.t = (k) => k;
  vm.runInNewContext(
    `(function () {
        var _thisSocket = S.socket;
        function clearPendingUserActivityCancel() {}
        function emitAssistantSpeechCancel(src) {
            window.dispatchEvent(new CustomEvent('neko-assistant-speech-cancel', {
                detail: { turnId: S.assistantTurnId || null, source: src }
            }));
        }
        function clearPendingAssistantTurnStart() {
            S.assistantPendingTurnServerId = null;
            S.assistantTurnAwaitingBubble = false;
        }
        function logAssistantLifecycle() {}
        function notifyStickerTurnState() {}
        function removeExternalAsrPreview() {}
        function clearLocalAsrPreparingNotice() {}
        function patchSessionControls() {}
        function textSendButton() { return null; }
        function textInputBox() { return null; }
        function screenshotButton() { return null; }
        function connectWebSocket() {}
        ${discSlice}
        ${oncloseSlice}
        S.socket.onclose();
    })()`,
    {
      S: wsState,
      services: { life: { reset() { lifeResets += 1; } } },
      window: h.window,
      document: { getElementById() { return null; } },
      console: { log() {}, warn() {} },
      clearInterval() {},
      clearTimeout() {},
      setTimeout() { return 1; },
      Object,
      CustomEvent: function CustomEvent(type, init) {
        return { type, detail: init ? init.detail : null };
      },
      String,
    },
  );

  assert.equal(lifeResets, 1, 'socket_close must reset the studio once');
  assert.equal(wsState.suppressAssistantStreamUntilNextSession, false, 'P2: socket_close must NOT latch suppressAssistantStreamUntilNextSession');
  assert.equal(h.I.state.turnLifecycle, null, 'P2: socket_close must clear turnLifecycle');
  assert.equal(pipeline.getSnapshot().turnId, null, 'P2: socket_close must clear pipeline turnId');
  assert.equal(pipeline.isInFlight(), false, 'P2: socket_close must clear pipeline in-flight state');
  assert.equal(h.host.getState().messages.length, 1, 'P2: structured streaming socket_close must not duplicate _state.buffer');
  assert.equal(h.host.getState().messages[0].status, 'sent', 'P2: socket_close must finalize live streaming bubble to sent');
  assert.equal(h.I.isLiveAssistantTurnInProgress(), false, 'P2: isLiveAssistantTurnInProgress must unblock after socket_close');
  galgameFetches = 0;
  h.I.refetchGalgameOptionsAfterOpen();
  await flushMicrotasks();
  assert.equal(galgameFetches, 1, 'P2: reopening chat after mid-stream socket_close must unblock GalGame refetch');
});

test('Greptile P1 pc=4960282489: socket_close flushes queued realistic sentences and trailing buffer without losing text or duplicating on worker wakeup', async () => {
  const MINIMIZE_SRC = readMigratedPartSource(
    'static/app/app-react-chat-window/minimize-and-idle-dock.js',
    { repoRoot: ROOT },
  );
  const WEBSOCKET_SRC = readWebSocketSource();

  const h = createHostHarness({ storeMode: 'store', withAdapter: true });
  assert.equal(h.I.mountWindow(), true);
  const pipeline = h.window.AssistantTurnPipeline;

  // Wire real turn/cancel listeners from resize-drag-and-api.js
  const startAnchor = "        window.addEventListener('neko-assistant-turn-start', function (event";
  const endAnchor = "        // Refresh option list whenever an ordinary assistant turn finishes streaming.";
  const sliceStart = RESIZE_SRC.indexOf(startAnchor);
  const sliceEnd = RESIZE_SRC.indexOf(endAnchor, sliceStart);
  assert.ok(sliceStart >= 0 && sliceEnd > sliceStart);
  runHostListener(
    transpileTsSource(`(function () { ${RESIZE_SRC.slice(sliceStart, sliceEnd)} })()`, 'resize-drag-and-api.ts', { repoRoot: ROOT }),
    { window: h.window, I: h.I, Date, Object, String, Boolean, Array },
  );

  // Wire real refetchGalgameOptionsAfterOpen
  const refetchAnchor = '    function refetchGalgameOptionsAfterOpen() {';
  const refetchEndAnchor = '    I.refetchGalgameOptionsAfterOpen = refetchGalgameOptionsAfterOpen;';
  const refetchStart = MINIMIZE_SRC.indexOf(refetchAnchor);
  const refetchEnd = MINIMIZE_SRC.indexOf(refetchEndAnchor, refetchStart);
  assert.ok(refetchStart >= 0 && refetchEnd > refetchStart);
  let galgameFetches = 0;
  h.I.state.galgameModeEnabled = true;
  h.I.getOverlay = () => ({ hidden: false });
  h.I.fetchPendingIcebreakerGalgameHandoffOrLatest = () => {
    galgameFetches += 1;
  };
  runHostListener(
    transpileTsSource(`(function () { ${MINIMIZE_SRC.slice(refetchStart, refetchEnd + refetchEndAnchor.length)} })()`, 'minimize-and-idle-dock.ts', { repoRoot: ROOT }),
    { I: h.I, window: h.window },
  );

  const discAnchor = '    function clearAssistantLifecycleOnDisconnect(source) {';
  const discEndAnchor = '    function stopAssistantTextOutputOnSessionEnd(source) {';
  const discStart = WEBSOCKET_SRC.indexOf(discAnchor);
  const discEnd = WEBSOCKET_SRC.indexOf(discEndAnchor, discStart);
  assert.ok(discStart >= 0 && discEnd > discStart);
  const discSlice = WEBSOCKET_SRC.slice(discStart, discEnd);
  const oncloseAnchor = '        S.socket.onclose = function (';
  const oncloseEndAnchor = '\n        };';
  const oncloseStart = WEBSOCKET_SRC.indexOf(oncloseAnchor);
  const oncloseEnd = WEBSOCKET_SRC.indexOf(oncloseEndAnchor, oncloseStart);
  assert.ok(oncloseStart >= 0 && oncloseEnd > oncloseStart);
  const oncloseSlice = WEBSOCKET_SRC.slice(oncloseStart, oncloseEnd + oncloseEndAnchor.length);

  const runDisconnect = (wsState) => {
    let lifeResets = 0;
    wsState.socket = {};
    if (typeof h.window.t !== 'function') h.window.t = (k) => k;
    vm.runInNewContext(
      `(function () {
          var _thisSocket = S.socket;
          function clearPendingUserActivityCancel() {}
          function emitAssistantSpeechCancel(src) {
              window.dispatchEvent(new CustomEvent('neko-assistant-speech-cancel', {
                  detail: { turnId: S.assistantTurnId || null, source: src }
              }));
          }
          function clearPendingAssistantTurnStart() {
              S.assistantPendingTurnServerId = null;
              S.assistantTurnAwaitingBubble = false;
          }
          function logAssistantLifecycle() {}
          function notifyStickerTurnState() {}
          function removeExternalAsrPreview() {}
          function clearLocalAsrPreparingNotice() {}
          function patchSessionControls() {}
          function textSendButton() { return null; }
          function textInputBox() { return null; }
          function screenshotButton() { return null; }
          function connectWebSocket() {}
          ${discSlice}
          ${oncloseSlice}
          S.socket.onclose();
      })()`,
      {
        S: wsState,
        services: { life: { reset() { lifeResets += 1; } } },
        window: h.window,
        document: { getElementById() { return null; } },
        console: { log() {}, warn() {} },
        clearInterval() {},
        clearTimeout() {},
        setTimeout() { return 1; },
        Object,
        CustomEvent: function CustomEvent(type, init) {
          return { type, detail: init ? init.detail : null };
        },
        String,
      },
    );
    assert.equal(lifeResets, 1, 'socket_close must reset the studio once');
  };

  // --- Case 1: Post-turn_end realistic queue sleeping 2000ms between sentences ---
  let turnStartSpuriousCalls = 0;
  h.window.ensureAssistantTurnStarted = () => {
    turnStartSpuriousCalls += 1;
  };
  const wsState1 = {
    assistantTurnId: 'turn-realistic-post-end',
    assistantPendingTurnServerId: null,
    assistantSpeechActiveTurnId: 'turn-realistic-post-end',
    assistantTurnRequestId: 'req-r1',
    assistantTurnAwaitingBubble: false,
    suppressAssistantStreamUntilNextSession: false,
    incomingAudioEpoch: 0,
    incomingAudioBlobQueue: [],
    pendingAudioChunkMetaQueue: [],
  };
  h.window.appState = wsState1;
  pipeline.beginTurn({ turnId: 'turn-realistic-post-end' });
  h.window.appendMessage('第一句已经显示。第二句正在队列等待。第三句也在队列等待。', 'assistant', true, {
    turn_id: 'turn-realistic-post-end',
  });
  pipeline.sealTurnEnd('turn-realistic-post-end');
  await flushMicrotasks();

  // First bubble rendered immediately; sentences 2 & 3 are sleeping on the 2000ms realistic timer
  assert.equal(h.host.getState().messages.length, 1, 'precondition: only first sentence rendered while worker sleeps');
  assert.equal(pipeline.hasPendingOutputBacklog(), true, 'precondition: queued sentences still pending');
  assert.ok(h.timeouts.size >= 1, 'precondition: processRealisticQueue sleeping on timer');

  let drainOutcome = null;
  const drainWait = pipeline.whenDrained('turn-realistic-post-end').then((res) => {
    drainOutcome = res;
    return res;
  });

  // WebSocket drops during the 2000ms inter-bubble wait
  runDisconnect(wsState1);
  await flushMicrotasks();
  await drainWait;

  const textsAfterClose = Array.from(h.host.getState().messages, (m) => m.blocks[0].text);
  assert.deepEqual(
    textsAfterClose,
    ['第一句已经显示。', '第二句正在队列等待。', '第三句也在队列等待。'],
    'socket_close must flush all received queued sentences instead of deleting them',
  );
  assert.ok(
    h.host.getState().messages.every((m) => m.status === 'sent'),
    'all flushed sentences must be settled to sent',
  );
  assert.deepEqual(
    { ...drainOutcome },
    { drained: true, cancelled: false },
    'matching drain waiter must resolve drained:true',
  );
  assert.equal(pipeline.getPendingDrainWaiterCount(), 0, 'no leaked drain waiters after socket_close');
  assert.equal(wsState1.suppressAssistantStreamUntilNextSession, false);
  assert.equal(h.I.isLiveAssistantTurnInProgress(), false);

  // Wake up the sleeping processRealisticQueue timer — must exit cleanly with zero duplicate bubbles
  for (const [, entry] of Array.from(h.timeouts.entries())) {
    if (typeof entry.fn === 'function') entry.fn();
  }
  await flushMicrotasks();
  assert.equal(h.host.getState().messages.length, 3, 'waking sleeping queue worker must not duplicate flushed bubbles');

  // --- Case 2: Mid-stream socket_close before turn_end flushes queued sentence + trailing unpunctuated buffer ---
  h.host.clearMessages();
  h.timeouts.clear();
  const wsState2 = {
    assistantTurnId: 'turn-realistic-mid-stream',
    assistantPendingTurnServerId: 'turn-realistic-mid-stream',
    assistantSpeechActiveTurnId: 'turn-realistic-mid-stream',
    assistantTurnRequestId: 'req-r2',
    assistantTurnAwaitingBubble: false,
    suppressAssistantStreamUntilNextSession: false,
    incomingAudioEpoch: 0,
    incomingAudioBlobQueue: [],
    pendingAudioChunkMetaQueue: [],
  };
  h.window.appState = wsState2;
  h.window.dispatchEvent({
    type: 'neko-assistant-turn-start',
    detail: { turnId: 'turn-realistic-mid-stream', meta: { source: 'chat' } },
  });
  pipeline.beginTurn({ turnId: 'turn-realistic-mid-stream' });
  h.window.appendMessage('中段第一句。中段第二句。尚未带句号的尾巴', 'assistant', true, {
    turn_id: 'turn-realistic-mid-stream',
  });
  // Also inject a null-turnId queued item to verify suppressTurnStart prevents fabricating a new turn on disconnect
  h.window._assistantReplyQueue.push({ text: '匿名尾句。', turnId: null });
  await flushMicrotasks();
  assert.equal(h.host.getState().messages.length, 1);
  assert.equal(h.host.getState().messages[0].status, 'streaming', 'precondition: bubble 1 is streaming before turn_end');

  turnStartSpuriousCalls = 0;
  runDisconnect(wsState2);
  await flushMicrotasks();

  const midTexts = Array.from(h.host.getState().messages, (m) => m.blocks[0].text);
  assert.deepEqual(
    midTexts,
    ['中段第一句。', '中段第二句。', '匿名尾句。', '尚未带句号的尾巴'],
    'mid-stream socket_close must flush queued sentences and trailing buffer',
  );
  assert.ok(h.host.getState().messages.every((m) => m.status === 'sent'));
  assert.equal(turnStartSpuriousCalls, 0, 'disconnect flush must never fabricate a spurious turn-start');
  assert.equal(h.I.state.turnLifecycle, null);
  assert.equal(h.I.isLiveAssistantTurnInProgress(), false);

  galgameFetches = 0;
  h.I.refetchGalgameOptionsAfterOpen();
  await flushMicrotasks();
  assert.equal(galgameFetches, 1, 'reopening chat after mid-stream realistic socket_close must unblock GalGame refetch');

  // Reconnect resumes streaming cleanly for a brand new turn
  pipeline.beginTurn({ turnId: 'turn-after-reconnect' });
  h.window.appendMessage('重连后的新回复。', 'assistant', false, { turn_id: 'turn-after-reconnect' });
  pipeline.sealTurnEnd('turn-after-reconnect');
  await flushMicrotasks();
  assert.equal(h.host.getState().messages.length, 5);
  assert.equal(h.host.getState().messages[4].blocks[0].text, '重连后的新回复。');
  assert.equal(h.host.getState().messages[4].status, 'sent');

  // --- Case 3: Anonymous (no turn_id) realistic queue on socket_close must NOT call ensureAssistantTurnStarted ---
  h.host.clearMessages();
  h.timeouts.clear();
  pipeline.reset('test-anon-disconnect');
  const wsState3 = {
    assistantTurnId: null,
    assistantPendingTurnServerId: null,
    assistantSpeechActiveTurnId: null,
    assistantTurnRequestId: null,
    assistantTurnAwaitingBubble: false,
    suppressAssistantStreamUntilNextSession: false,
    incomingAudioEpoch: 0,
    incomingAudioBlobQueue: [],
    pendingAudioChunkMetaQueue: [],
  };
  h.window.appState = wsState3;
  h.window._assistantReplyQueue.push({ text: '无轮次标识的队列句。', turnId: null });
  turnStartSpuriousCalls = 0;
  runDisconnect(wsState3);
  await flushMicrotasks();
  assert.equal(turnStartSpuriousCalls, 0, 'anonymous disconnect flush must never call ensureAssistantTurnStarted');
  assert.deepEqual(
    Array.from(h.host.getState().messages, (m) => m.blocks[0].text),
    ['无轮次标识的队列句。'],
  );
  assert.equal(h.host.getState().messages[0].status, 'sent');
});

test('CodeRabbit Minor pc=4960427582: failed local user bubble during switch rollback keeps restorable assistant bubble streaming and restores turnLifecycle', () => {
  const h = createHostHarness({ storeMode: 'store', withAdapter: false });
  assert.equal(h.I.mountWindow(), true);
  const store = h.createdStores[0];

  h.host.setMessages([
    {
      id: 'm-stream-1',
      role: 'assistant',
      turnId: 'turn-restore-live',
      blocks: [{ type: 'text', text: '正在输出一半的回复' }],
      status: 'streaming',
    },
  ]);
  h.I.setTurnLifecycle({
    turnId: 'turn-restore-live',
    acceptStreaming: true,
    turnEnded: false,
  });

  const snapshot = h.host.captureSwitchSnapshot();
  h.host.clearMessages();
  h.I.setTurnLifecycle(null);

  // User attempted to send text while socket was retired -> local failed user bubble only
  h.host.appendMessage({
    id: 'm-user-failed-1',
    role: 'user',
    blocks: [{ type: 'text', text: '切角期间发送失败的消息' }],
    status: 'failed',
  });

  h.host.restoreSwitchSnapshot(snapshot, {
    rescheduleGalgame: false,
    restoreTurnLifecycle: true,
  });

  const msgs = h.host.getState().messages;
  assert.equal(msgs.length, 2, 'both snapshot assistant bubble and failed local user bubble must be preserved');
  assert.equal(msgs[0].id, 'm-stream-1');
  assert.equal(msgs[0].status, 'streaming', 'failed user bubble must NOT settle a restorable streaming assistant bubble');
  assert.equal(msgs[1].id, 'm-user-failed-1');
  assert.equal(msgs[1].status, 'failed', 'failed local user bubble must remain preserved');
  assert.deepEqual(
    { ...store.getSnapshot().turnLifecycle },
    { turnId: 'turn-restore-live', acceptStreaming: true, turnEnded: false },
    'failed user bubble must NOT block restoring snapshot.turnLifecycle',
  );

  // Control: a real live post-clear message (sent user or assistant message) MUST still settle streaming & block turnLifecycle restore
  h.host.clearMessages();
  h.I.setTurnLifecycle(null);
  h.host.appendMessage({
    id: 'm-user-sent-2',
    role: 'user',
    blocks: [{ type: 'text', text: '真正发出去的新消息' }],
    status: 'sent',
  });
  h.host.restoreSwitchSnapshot(snapshot, {
    rescheduleGalgame: false,
    restoreTurnLifecycle: true,
  });

  const msgsAfterLive = h.host.getState().messages;
  assert.equal(msgsAfterLive.length, 2);
  assert.equal(msgsAfterLive[0].status, 'sent', 'live post-clear user message must settle snapshot streaming bubble');
  assert.equal(store.getSnapshot().turnLifecycle, null, 'live post-clear user message must keep turnLifecycle cleared');
});

test('adv-frontend-2 R7 P2: Phase 1 terminal flag resets at snapshot boundary so Phase 2 rollback restores live/completed turn-2 while still blocking dropped Phase 2 terminals', async () => {
  const APP_CHAR_SRC = flatDomainScript('static/app/app-character.js', { preserveSource: true });
  const MINIMIZE_SRC = readMigratedPartSource(
    'static/app/app-react-chat-window/minimize-and-idle-dock.js',
    { repoRoot: ROOT },
  );
  const WEBSOCKET_SRC = readWebSocketSource();

  const backfillAnchor = "            if (previousChatTurnState && typeof previousChatTurnState === 'object' && previousAssistantTurnLifecycle) {";
  const backfillEndAnchor = '            chatUiClearedForSwitch = true;';
  const backfillStart = APP_CHAR_SRC.indexOf(backfillAnchor);
  const backfillEnd = APP_CHAR_SRC.indexOf(backfillEndAnchor, backfillStart);
  assert.ok(backfillStart >= 0 && backfillEnd > backfillStart, 'failed to slice Phase 1->2 backfill & reset boundary');
  const backfillAndResetSlice = APP_CHAR_SRC.slice(backfillStart, backfillEnd + backfillEndAnchor.length);

  const restoreAnchor = '        const restorePreviousChatUi = () => {';
  const restoreEndAnchor = '        // try 体里 line 486';
  const restoreStart = APP_CHAR_SRC.indexOf(restoreAnchor);
  const restoreEnd = APP_CHAR_SRC.indexOf(restoreEndAnchor, restoreStart);
  assert.ok(restoreStart >= 0 && restoreEnd > restoreStart, 'failed to slice restorePreviousChatUi');
  const restoreFnSlice = APP_CHAR_SRC.slice(restoreStart, restoreEnd);

  const discardAnchor = '            if (!response.will_retry) {';
  const discardEndAnchor = '            window.assistantReplyCurrentTurnId = null;';
  const discardStart = WEBSOCKET_SRC.indexOf(discardAnchor);
  const discardEnd = WEBSOCKET_SRC.indexOf(discardEndAnchor, discardStart);
  assert.ok(discardStart >= 0 && discardEnd > discardStart);
  const discardSlice = WEBSOCKET_SRC.slice(discardStart, discardEnd + discardEndAnchor.length);

  const onMsgStartAnchor = 'return function dispatchMessage(event, _thisSocket) {';
  const onMsgEndAnchor = '        // Binary audio data';
  const onMsgStart = WEBSOCKET_SRC.indexOf(onMsgStartAnchor);
  const onMsgEnd = WEBSOCKET_SRC.indexOf(onMsgEndAnchor, onMsgStart);
  assert.ok(onMsgStart >= 0 && onMsgEnd > onMsgStart);
  const onMsgGuardSlice = WEBSOCKET_SRC.slice(onMsgStart + onMsgStartAnchor.length, onMsgEnd);

  const WebSocketMock = { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 };

  function setupHarness() {
    const h = createHostHarness({ storeMode: 'store', withAdapter: true });
    assert.equal(h.I.mountWindow(), true);
    const store = h.createdStores[0];
    const pipeline = h.window.AssistantTurnPipeline;

    // Wire real turn/cancel listeners from resize-drag-and-api.js
    const startAnchor = "        window.addEventListener('neko-assistant-turn-start', function (event";
    const endAnchor = '        // Refresh option list whenever an ordinary assistant turn finishes streaming.';
    const sliceStart = RESIZE_SRC.indexOf(startAnchor);
    const sliceEnd = RESIZE_SRC.indexOf(endAnchor, sliceStart);
    assert.ok(sliceStart >= 0 && sliceEnd > sliceStart);
    runHostListener(
      transpileTsSource(`(function () { ${RESIZE_SRC.slice(sliceStart, sliceEnd)} })()`, 'resize-drag-and-api.ts', { repoRoot: ROOT }),
      { window: h.window, I: h.I, Date, Object, String, Boolean, Array },
    );

    // Track GalGame reschedule calls
    const refetchAnchor = '    function refetchGalgameOptionsAfterOpen() {';
    const refetchEndAnchor = '    I.refetchGalgameOptionsAfterOpen = refetchGalgameOptionsAfterOpen;';
    const refetchStart = MINIMIZE_SRC.indexOf(refetchAnchor);
    const refetchEnd = MINIMIZE_SRC.indexOf(refetchEndAnchor, refetchStart);
    assert.ok(refetchStart >= 0 && refetchEnd > refetchStart);
    let galgameFetches = 0;
    h.I.state.galgameModeEnabled = true;
    h.I.getOverlay = () => ({ hidden: false });
    h.I.fetchPendingIcebreakerGalgameHandoffOrLatest = () => {
      galgameFetches += 1;
    };
    h.I.fetchGalgameOptionsForLatestTurn = () => {
      galgameFetches += 1;
    };
    runHostListener(
      transpileTsSource(`(function () { ${MINIMIZE_SRC.slice(refetchStart, refetchEnd + refetchEndAnchor.length)} })()`, 'minimize-and-idle-dock.ts', { repoRoot: ROOT }),
      { I: h.I, window: h.window },
    );

    return { h, store, pipeline, getGalgameFetches: () => galgameFetches, resetGalgameFetches: () => { galgameFetches = 0; } };
  }

  function triggerLiveDiscard(h, S, sock, response) {
    vm.runInNewContext(
      `(function () {
          var _thisSocket = sock;
          function resolveAssistantRequestId(reqId) { return reqId || ''; }
          function emitAssistantSpeechCancel() { S.assistantSpeechActiveTurnId = null; }
          function clearPendingAssistantTurnStart() {
              S.assistantPendingTurnServerId = null;
              S.assistantTurnAwaitingBubble = false;
              S.pendingTextTurnSubmitAt = 0;
          }
          function clearPendingPartialPolicyStatus() {}
          ${discardSlice}
      })()`,
      {
        S,
        sock,
        response,
        window: h.window,
        console: { log() {}, warn() {} },
        Date,
        String,
        CustomEvent: function CustomEvent(type, init) {
          return { type, detail: init ? init.detail : null };
        },
      },
    );
  }

  function runBackfillAndRollback(h, S, oldSock, previousAssistantTurnLifecycle, { dropPhase2TurnEnd } = {}) {
    // Attach retired-socket onmessage guard so Phase 2 dropped frames are handled by real production code
    S.socket = oldSock;
    vm.runInNewContext(
      `(function () {
          var _thisSocket = S.socket;
          S.socket.onmessage = function (event) { ${onMsgGuardSlice}
          };
      })()`,
      {
        window: h.window,
        S,
        Blob: class FakeBlob {},
        JSON,
        Number,
        Object,
        String,
        console: { log() {}, warn() {} },
      },
    );

    // Retire old socket and capture snapshots (matching app-character.js L1659-1710)
    S.socket = null;
    const previousReactSwitchSnapshot = h.host.captureSwitchSnapshot();
    const previousChatTurnState = h.window.AssistantTurnPipeline.captureSwitchSnapshot();
    vm.runInNewContext(
      `(function () {
          var _switchOldSocket = oldSock;
          var chatUiClearedForSwitch = false;
          ${backfillAndResetSlice}
      })()`,
      {
        S,
        oldSock,
        previousChatTurnState,
        previousAssistantTurnLifecycle,
        String,
        Boolean,
      },
    );

    h.host.clearMessages();
    h.I.setTurnLifecycle(null);
    h.window.AssistantTurnPipeline.reset('character-switch');

    if (dropPhase2TurnEnd) {
      oldSock.onmessage({ data: JSON.stringify({ type: 'system', data: 'turn end' }) });
    }

    vm.runInNewContext(
      `(function () {
          var switchHasCommitted = false;
          var _switchOldSocket = oldSock;
          var chatUiClearedForSwitch = true;
          var previousDocumentTitle = 'Old Title';
          var previousReactMessages = null;
          ${restoreFnSlice}
          restorePreviousChatUi();
      })()`,
      {
        window: h.window,
        document: { title: 'New Title' },
        console: { warn() {} },
        S,
        WebSocket: WebSocketMock,
        Object,
        String,
        Boolean,
        Array,
        Set,
        oldSock,
        previousReactSwitchSnapshot,
        previousChatTurnState,
        previousAssistantTurnLifecycle,
      },
    );
  }

  // Subcase A: Phase 1 live response_discarded(!will_retry) cancels turn-1, then turn-2 starts streaming on live socket
  // before L1659 retire; Phase 2 fails without dropping frames -> turn-2 must restore streaming + lifecycle + pipeline.
  {
    const { h, store, pipeline } = setupHarness();
    const oldSock = { readyState: WebSocketMock.OPEN, _nekoDroppedTurnTerminal: false };
    const S = {
      socket: oldSock,
      isSwitchingCatgirl: true,
      assistantTurnId: 'turn-1',
      assistantPendingTurnServerId: 'srv-1',
      assistantSpeechActiveTurnId: 'turn-1',
      assistantTurnAwaitingBubble: false,
      assistantTurnRequestId: 'req-1',
      assistantTurnCompletedId: null,
      assistantTurnSettledId: null,
      incomingAudioEpoch: 0,
      incomingAudioBlobQueue: [],
      pendingAudioChunkMetaQueue: [],
    };
    h.window.appState = S;
    const prevLifecycle = {
      assistantTurnId: 'turn-1',
      assistantPendingTurnServerId: 'srv-1',
      assistantTurnAwaitingBubble: false,
      assistantTurnRequestId: 'req-1',
    };
    pipeline.beginTurn({ turnId: 'turn-1' });
    S.assistantTurnId = null;
    S.assistantPendingTurnServerId = null;
    S.assistantSpeechActiveTurnId = null;

    // Phase 1: turn-1 discarded terminally -> sets _nekoDroppedTurnTerminal = true
    triggerLiveDiscard(h, S, oldSock, {
      type: 'response_discarded',
      reason: 'RESPONSE_LENGTH_TRUNCATED',
      will_retry: false,
      request_id: 'req-1',
    });
    assert.equal(oldSock._nekoDroppedTurnTerminal, true);

    // Phase 1: new turn-2 starts streaming on the still-live socket before retirement
    S.assistantTurnId = 'turn-2';
    h.window.dispatchEvent({
      type: 'neko-assistant-turn-start',
      detail: { turnId: 'turn-2', meta: { source: 'chat' } },
    });
    pipeline.beginTurn({ turnId: 'turn-2' });
    h.window.appendMessage('## 新回合正在流式输出\n- 第一段', 'assistant', true, { turn_id: 'turn-2' });
    await flushMicrotasks();
    assert.equal(h.host.getState().messages[0].status, 'streaming');

    runBackfillAndRollback(h, S, oldSock, prevLifecycle, { dropPhase2TurnEnd: false });
    assert.equal(oldSock._nekoDroppedTurnTerminal, false, 'Phase 1 terminal flag must reset at snapshot boundary');
    assert.equal(h.host.getState().messages[0].status, 'streaming', 'live turn-2 bubble must remain streaming after clean Phase 2 rollback');
    assert.equal(store.getSnapshot().turnLifecycle.turnId, 'turn-2', 'live turn-2 lifecycle must be restored');
    assert.equal(pipeline.getSnapshot().turnId, 'turn-2', 'live turn-2 pipeline state must be restored');
    assert.equal(S.assistantTurnId, 'turn-2');
  }

  // Subcase B: Phase 1 terminal event followed by completed turn-b2 -> clean Phase 2 rollback must reschedule GalGame
  {
    const { h, pipeline, getGalgameFetches, resetGalgameFetches } = setupHarness();
    const oldSock = { readyState: WebSocketMock.OPEN, _nekoDroppedTurnTerminal: true };
    const S = {
      socket: oldSock,
      isSwitchingCatgirl: true,
      assistantTurnId: null,
      assistantPendingTurnServerId: null,
      assistantSpeechActiveTurnId: null,
      assistantTurnAwaitingBubble: false,
      assistantTurnRequestId: null,
      assistantTurnCompletedId: 'turn-b2',
      assistantTurnSettledId: null,
    };
    h.window.appState = S;
    const prevLifecycle = {
      assistantTurnId: 'turn-b1',
      assistantPendingTurnServerId: null,
      assistantTurnAwaitingBubble: false,
      assistantTurnRequestId: null,
    };

    h.window.dispatchEvent({
      type: 'neko-assistant-turn-start',
      detail: { turnId: 'turn-b2', meta: { source: 'chat' } },
    });
    pipeline.beginTurn({ turnId: 'turn-b2' });
    h.window.appendMessage('完整的新回合回复。', 'assistant', true, { turn_id: 'turn-b2' });
    pipeline.flushAndSealTurnEnd('turn-b2');
    h.I.setTurnLifecycle({ turnId: 'turn-b2', acceptStreaming: false, turnEnded: true });
    await flushMicrotasks();
    // Simulate interrupted GalGame fetch right before switch clears messages
    h.I.state.galgameOptionsLoading = true;
    resetGalgameFetches();

    runBackfillAndRollback(h, S, oldSock, prevLifecycle, { dropPhase2TurnEnd: false });
    await flushMicrotasks();
    assert.equal(getGalgameFetches(), 1, 'completed turn-b2 rollback must reschedule GalGame when Phase 2 dropped no terminal frames');
  }

  // Subcase C (Control): If Phase 2 retired socket DOES drop turn end for turn-2, rollback must STILL settle turn-2
  {
    const { h, store, pipeline } = setupHarness();
    const oldSock = { readyState: WebSocketMock.OPEN, _nekoDroppedTurnTerminal: true };
    const S = {
      socket: oldSock,
      isSwitchingCatgirl: true,
      assistantTurnId: 'turn-2-dropped',
      assistantPendingTurnServerId: null,
      assistantSpeechActiveTurnId: 'turn-2-dropped',
      assistantTurnAwaitingBubble: false,
      assistantTurnRequestId: null,
      assistantTurnCompletedId: null,
      assistantTurnSettledId: null,
    };
    h.window.appState = S;
    h.window.dispatchEvent({
      type: 'neko-assistant-turn-start',
      detail: { turnId: 'turn-2-dropped', meta: { source: 'chat' } },
    });
    pipeline.beginTurn({ turnId: 'turn-2-dropped' });
    h.window.appendMessage('## 退役期间结束的新回合\n- 段落', 'assistant', true, { turn_id: 'turn-2-dropped' });
    await flushMicrotasks();

    runBackfillAndRollback(h, S, oldSock, { assistantTurnId: 'turn-1' }, { dropPhase2TurnEnd: true });
    assert.equal(oldSock._nekoDroppedTurnTerminal, true, 'Phase 2 dropped turn end must re-arm _nekoDroppedTurnTerminal');
    assert.equal(h.host.getState().messages[0].status, 'sent', 'Phase 2 dropped turn end must settle turn-2 bubble to sent');
    assert.equal(store.getSnapshot().turnLifecycle, null);
    assert.equal(pipeline.getSnapshot().turnId, null);
  }
});
