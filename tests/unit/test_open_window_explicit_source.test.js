'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

// Behavioral regression tests for #4902 C4 peripheral openWindow({ source }) closure:
// verifies the first 6 newly closed production files (7 call sites) pass their exact
// launch-lattice `source` at runtime (the 7th file, static/tutorial/icebreaker/new-user-icebreaker.js,
// is covered at runtime in tests/unit/new_user_icebreaker_stale_session.test.js), and proves
// end-to-end against the real ChatWindowLaunchCoordinator that lower-priority callers obey
// the closed 7-entry lattice both during boot and after model-manager unblock resume.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');

function readRepo(relPath) {
  return fs.readFileSync(path.join(ROOT, relPath), 'utf8');
}

function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

function extractClassMethod(source, methodName) {
  const marker = `    ${methodName}(`;
  const start = source.indexOf(marker);
  assert.notEqual(start, -1, `Method ${methodName} not found`);
  let idx = source.indexOf('{', start);
  let depth = 0;
  for (; idx < source.length; idx += 1) {
    const ch = source[idx];
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(start, idx + 1);
    }
  }
  throw new Error(`Unclosed method ${methodName}`);
}

test('C4 runtime: app-nekopower-ask.js focusChatForApproval calls openWindow({ source: "user" })', () => {
  const openCalls = [];
  const win = {
    location: { pathname: '/' },
    reactChatWindowHost: {
      openWindow(opts) {
        openCalls.push(opts);
      },
    },
    addEventListener() {},
    removeEventListener() {},
  };
  win.window = win;
  const ctx = {
    window: win,
    document: { createElement: () => ({ style: {}, dataset: {}, classList: { add() {} }, appendChild() {} }) },
    console: { log() {}, warn() {}, error() {} },
    Object,
    Array,
    String,
    Number,
    Boolean,
    Date,
    Math,
    JSON,
    Promise,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(flatDomainScript('static/app/app-nekopower-ask.js'), ctx, { filename: 'app-nekopower-ask.js' });

  const focused = win.NekoPowerAsk.focusChatForApproval({ taskId: 'task-42' }, { id: 'q-1' });
  assert.equal(focused, true);
  assert.deepEqual(plain(openCalls), [{ source: 'user' }]);
});

test('C4 runtime: theater/curtain/mirror.js show() calls openWindow({ source: "theater" })', () => {
  const openCalls = [];
  let chan = null;
  class FakeBroadcastChannel {
    constructor() {
      chan = this;
    }
    postMessage() {}
  }
  const win = {
    __LANLAN_IS_ELECTRON_PET__: true,
    BroadcastChannel: FakeBroadcastChannel,
    nekoGalCurtain: { enabled: () => true, state: () => ({ active: true, sessionId: 'sess-1' }) },
    reactChatWindowHost: {
      setViewProps() {},
      openWindow(opts) {
        openCalls.push(opts);
      },
      closeWindow() {},
      setOnTheaterSubmit() {},
      setOnTheaterSuggestedInputSelect() {},
      setOnTheaterEnd() {},
    },
    setInterval: () => 0,
  };
  win.window = win;
  const doc = {
    getElementById: () => ({ style: {} }),
    body: { classList: { add() {}, remove() {} } },
    createElement: () => ({}),
    head: { appendChild() {} },
  };
  vm.runInContext(
    readRepo('static/theater/curtain/mirror.js'),
    vm.createContext(Object.assign(win, { document: doc })),
    { filename: 'static/theater/curtain/mirror.js' }
  );

  chan.onmessage({
    data: { t: 'props', sessionId: 'sess-1', props: { theaterPresentation: { active: true } } },
  });
  assert.deepEqual(plain(openCalls), [{ source: 'theater' }]);
});

test('C4 runtime: tutorial/click-guide/home-steps.js prepareChat() calls openWindow({ source: "tutorial" })', async () => {
  const openCalls = [];
  let mounted = false;
  const api = {
    resolveTarget: () => null,
    waitUntil: async (predicate) => {
      if (predicate()) return;
      await new Promise((resolve) => setTimeout(resolve, 10));
      if (!predicate()) throw new Error('target_not_ready');
    },
  };
  const root = {
    NekoClickGuide: api,
    t: (k) => k,
    reactChatWindowHost: {
      getState: () => ({ mounted, chatSurfaceMode: 'compact', compactChatState: 'default', composerHidden: true }),
      openWindow: async (opts) => {
        openCalls.push(opts);
        mounted = true;
      },
      closeWindow: () => {},
      setChatSurfaceMode: () => {},
      setCompactChatState: () => {},
      setAvatarToolMenuOpen: () => {},
      deactivateAvatarTool: () => {},
      setCompactToolFanOpen: () => {},
      setCompactHistoryOpen: () => {},
    },
    setTimeout,
  };
  root.window = root;
  const ctx = {
    window: root,
    document: {
      getElementById: () => ({ hidden: true }),
      querySelector: () => null,
    },
    AbortController,
    console: { log() {}, warn() {}, error() {} },
    Object,
    Array,
    String,
    Number,
    Math,
    Promise,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(readRepo('static/tutorial/click-guide/home-steps.js'), ctx, {
    filename: 'static/tutorial/click-guide/home-steps.js',
  });

  const restore = await api.prepareChat();
  assert.deepEqual(plain(openCalls), [{ source: 'tutorial' }]);
  await restore();
});

test('C4 runtime: tutorial/core/universal-manager.js prepareYuiGuideCompactChatForTutorial calls openWindow({ source: "tutorial" }) in both local fallback branches', async () => {
  const src = readRepo('static/tutorial/core/universal-manager.js');
  const runIdSrc = extractClassMethod(src, 'currentYuiGuideLifecycleRunId');
  const methodSrc = extractClassMethod(src, 'prepareYuiGuideCompactChatForTutorial');

  async function runBranch({ hasNativeRelay }) {
    const openCalls = [];
    const postedMessages = [];
    const win = {
      addEventListener() {},
      removeEventListener() {},
      setTimeout: () => 1,
      clearTimeout() {},
      reactChatWindowHost: {
        getChatSurfaceMode: () => 'minimized',
        openWindow(opts) {
          openCalls.push(opts);
        },
      },
      appInterpage: hasNativeRelay
        ? null
        : {
            nekoBroadcastChannel: {
              postMessage(msg) {
                postedMessages.push(msg);
              },
            },
          },
      nekoTutorialOverlay: hasNativeRelay
        ? {
            relayToChat() {
              throw new Error('simulated relay failure so !posted fallback at L1378 runs');
            },
          }
        : null,
    };
    const hostObj = new Function(
      'window',
      'console',
      'YUI_GUIDE_COMPACT_CHAT_PREPARE_TIMEOUT_MS',
      `return ({ ${runIdSrc}, ${methodSrc} });`
    )(win, { log() {}, warn() {}, error() {} }, 5000);
    hostObj._avatarFloatingGuideStartupToken = 7;

    const ready = await hostObj.prepareYuiGuideCompactChatForTutorial();
    assert.equal(ready, true);
    return { openCalls, postedMessages, snapshot: hostObj._avatarFloatingChatSurfaceSnapshot };
  }

  // Branch 1 (L1348): single-window / no native chat relay -> prepares localHost directly
  const branch1 = await runBranch({ hasNativeRelay: false });
  assert.equal(branch1.postedMessages.length, 1);
  assert.equal(branch1.snapshot.localHostPrepared, true);
  assert.deepEqual(plain(branch1.openCalls), [{ source: 'tutorial' }]);

  // Branch 2 (L1378): native relay present (skips L1341) but relay fails and no channel (!posted) -> fallback localHost
  const branch2 = await runBranch({ hasNativeRelay: true });
  assert.equal(branch2.snapshot.localHostPrepared, false);
  assert.deepEqual(plain(branch2.openCalls), [{ source: 'tutorial' }]);
});

test('C4 runtime: tutorial/icebreaker/assistant-loading.js calls openWindow({ source: "tutorial" }) rather than config.source', async () => {
  const openCalls = [];
  const dispatched = [];
  const win = {
    setTimeout: (fn) => {
      fn();
      return 1;
    },
    dispatchEvent(evt) {
      dispatched.push(evt);
    },
    CustomEvent: class {
      constructor(type, init) {
        this.type = type;
        this.detail = init && init.detail;
      }
    },
  };
  win.window = win;
  const ctx = {
    window: win,
    CustomEvent: win.CustomEvent,
    console: { log() {}, warn() {}, error() {} },
    Object,
    String,
    Number,
    Math,
    Promise,
  };
  vm.createContext(ctx);
  vm.runInContext(readRepo('static/tutorial/icebreaker/assistant-loading.js'), ctx, {
    filename: 'static/tutorial/icebreaker/assistant-loading.js',
  });

  const session = { sessionId: 'ice-1' };
  const host = {
    openWindow(opts) {
      openCalls.push(opts);
    },
  };
  const ok = await win.NekoIcebreakerAssistantLoading.showAssistantFakeLoading({
    session,
    getActiveSession: () => session,
    shouldRender: () => true,
    waitForChatHost: async () => host,
    waitForMounted: async () => true,
    durationMs: 0,
    source: 'new_user_icebreaker',
  });
  assert.equal(ok, true);
  assert.deepEqual(plain(openCalls), [{ source: 'tutorial' }]);
  assert.equal(dispatched[0].detail.source, 'new_user_icebreaker');
});

test('C4 runtime: tutorial/yui-guide/director/chat-performance.js ensureChatVisible calls openWindow({ source: "tutorial" })', async () => {
  const openCalls = [];
  const perfMethods = {};
  const overlayEl = { id: 'react-chat-window-overlay', hidden: true };
  const ns = {
    extendDirector(obj) {
      Object.assign(perfMethods, obj);
    },
    resolveGuideLocale: () => 'zh-CN',
    INTRO_GREETING_REPLY_TEXT: '',
    INTRO_GREETING_REPLY_TEXT_KEY: '',
    DEFAULT_SPOTLIGHT_PADDING: 8,
    clamp: (v, lo, hi) => Math.max(lo, Math.min(hi, v)),
    formatGuideDebugText: (_k, t) => t,
    estimateGuideChatStreamDurationMs: () => 0,
  };
  const ctx = {
    window: {
      __YuiGuideDirector: ns,
      reactChatWindowHost: {
        ensureBundleLoaded: async () => {},
        openWindow(opts) {
          openCalls.push(opts);
        },
      },
    },
    document: {
      getElementById: (id) => (id === 'react-chat-window-overlay' ? overlayEl : null),
    },
    console: { log() {}, warn() {}, error() {} },
    Object,
    Array,
    Number,
    String,
    Math,
    Date,
    Promise,
  };
  ctx.window.window = ctx.window;
  vm.createContext(ctx);
  vm.runInContext(readRepo('static/tutorial/yui-guide/director/chat-performance.js'), ctx, {
    filename: 'static/tutorial/yui-guide/director/chat-performance.js',
  });

  const inputTarget = { id: 'composer' };
  const result = await perfMethods.ensureChatVisible.call({
    waitForElement: async (fn) => fn(),
    getChatInputTarget: () => inputTarget,
    getChatWindowTarget: () => null,
  });
  assert.equal(result, inputTarget);
  assert.deepEqual(plain(openCalls), [{ source: 'tutorial' }]);
});

test('C4 end-to-end lattice: explicit nekopower-ask/theater/tutorial intents obey priority 2 < 4 < 5 < 6 (user) during boot', async () => {
  const parts = {};
  const win = {
    reactChatWindowHost: {},
    dispatchEvent() {},
    addEventListener() {},
    innerWidth: 1280,
    innerHeight: 720,
  };
  win.window = win;
  const ctx = {
    window: win,
    document: { body: { classList: { contains: () => false, add() {}, remove() {} } } },
    Event: class {
      constructor(type) {
        this.type = type;
      }
    },
    console: { log() {}, warn() {}, error() {} },
    Object,
    Array,
    String,
    Number,
    Math,
    Date,
    Promise,
  };
  vm.createContext(ctx);
  const { chatHostContext, runMigratedPartInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
  chatHostContext(ctx, parts);
  runMigratedPartInContext('static/app/app-react-chat-window/bootstrap-03-launch-coordinator.js', ctx, {
    repoRoot: ROOT,
  }).initBootstrapLaunchCoordinator();

  function makeCoordinatorWithGate({ initiallyHiddenByModelManager = false } = {}) {
    let releaseBoot;
    let modelManagerHidden = initiallyHiddenByModelManager;
    const bootGate = new Promise((resolve) => {
      releaseBoot = resolve;
    });
    const overlay = { hidden: true };
    const machine = {
      isAuthoritativeSnapshotDriven: () => false,
      isMinimized: () => false,
      getSurfaceMode: () => 'compact',
      getLastRestorableSurfaceMode: () => 'compact',
      setVisible() {},
      getState: () => ({ lastSnapshotSeq: -1 }),
    };
    const coordinator = parts.createChatWindowLaunchCoordinator({
      shellStateMachine: machine,
      getOverlay: () => overlay,
      getShell: () => ({}),
      ensureBundleLoaded: () => bootGate,
      isMounted: () => true,
      mountWindow: () => true,
      isElectronChatWindow: () => false,
      isSameWindowChatHost: () => false,
      isMainUIHiddenByModelManager: () => modelManagerHidden,
      shouldDelayCompactSurfaceOpenForModel: () => false,
      dispatchWindowOpened() {},
      refetchGalgameOptionsAfterOpen() {},
      syncCompactSurfaceAnchor() {},
      seedCompactSurfaceAnchorForRender() {},
      scheduleCompactMinimizeBallTracking() {},
      scheduleMobileContentLayout() {},
      prewarmUserDisplayName() {},
    });
    return {
      coordinator,
      releaseBoot,
      setModelManagerHidden(next) {
        modelManagerHidden = next;
      },
    };
  }

  // Runtime contract: exact closed 7-entry LAUNCH_SOURCE_PRIORITY table (catches unquoted/extra keys)
  assert.deepEqual(plain(parts.LAUNCH_SOURCE_PRIORITY), {
    auto: 0,
    interpage: 1,
    'nekopower-ask': 2,
    audio: 3,
    theater: 4,
    tutorial: 5,
    user: 6,
  });

  // Scenario A: theater (4) + nekopower-ask (2) -> theater wins (bare openWindow() would have been user=6 and hijacked!)
  {
    const { coordinator, releaseBoot } = makeCoordinatorWithGate();
    const p1 = coordinator.openWindow({ auto: true, source: 'auto' });
    const p2 = coordinator.openWindow({ source: 'theater', desiredCompactState: 'input' });
    const p3 = coordinator.openWindow({ source: 'nekopower-ask' });
    assert.equal(p1, p2);
    assert.equal(p2, p3);
    const mid = coordinator.getState();
    assert.equal(mid.pendingIntent.source, 'theater');
    assert.equal(mid.pendingIntent.priority, 4);
    assert.equal(mid.pendingIntent.desiredCompactState, 'input');
    releaseBoot();
    const res = await p1;
    assert.equal(res.opened, true);
    assert.equal(res.intent.source, 'theater');
  }

  // Scenario B: tutorial (5) + theater (4) + nekopower-ask (2) -> tutorial wins; then explicit user (6) beats tutorial (5)
  {
    const { coordinator, releaseBoot } = makeCoordinatorWithGate();
    const p1 = coordinator.openWindow({ source: 'tutorial' });
    coordinator.openWindow({ source: 'theater' });
    coordinator.openWindow({ source: 'nekopower-ask' });
    assert.equal(coordinator.getState().pendingIntent.source, 'tutorial');
    assert.equal(coordinator.getState().pendingIntent.priority, 5);
    coordinator.openWindow({ source: 'user' });
    assert.equal(coordinator.getState().pendingIntent.source, 'user');
    assert.equal(coordinator.getState().pendingIntent.priority, 6);
    releaseBoot();
    const res = await p1;
    assert.equal(res.opened, true);
    assert.equal(res.intent.source, 'user');
  }

  // Scenario C: deferred theater (4) queued while blocked by model manager resumes as theater (4), never 'user' (6)
  {
    const { coordinator, releaseBoot, setModelManagerHidden } = makeCoordinatorWithGate({
      initiallyHiddenByModelManager: true,
    });
    const d1 = await coordinator.openWindow({ source: 'theater', desiredCompactState: 'input' });
    assert.equal(d1.opened, false);
    assert.equal(d1.deferred, 'model-manager-hidden');
    const d2 = await coordinator.openWindow({ source: 'nekopower-ask' });
    assert.equal(d2.opened, false);
    assert.equal(d2.deferred, 'model-manager-hidden');
    assert.equal(coordinator.getState().pendingDeferredIntent.source, 'theater');
    assert.equal(coordinator.getState().pendingDeferredIntent.priority, 4);

    setModelManagerHidden(false);
    const resumed = coordinator.handleModelManagerHiddenChange(false);
    assert.equal(resumed, true);
    const mid = coordinator.getState();
    assert.equal(mid.pendingDeferredIntent, null);
    assert.equal(mid.pendingIntent.source, 'theater');
    assert.equal(mid.pendingIntent.priority, 4);
    assert.equal(mid.pendingIntent.desiredCompactState, 'input');

    releaseBoot();
    await new Promise((resolve) => setImmediate(resolve));
    const finalState = coordinator.getState();
    assert.equal(finalState.bootPhase, 'ready');
    assert.equal(finalState.lastResolvedIntent.source, 'theater');
    assert.equal(finalState.lastResolvedIntent.priority, 4);
    assert.equal(finalState.lastResolvedIntent.desiredCompactState, 'input');
  }
});
