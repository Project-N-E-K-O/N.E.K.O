'use strict';

// Behavioral tests for ChatShellStateMachine (bootstrap-02-shell-state-machine.js)
// and ChatWindowLaunchCoordinator (bootstrap-03-launch-coordinator.js) wired into
// the full app-react-chat-window part stack loaded strictly in parts-manifest.json order.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');

const ROOT = path.resolve(__dirname, '../..');
const { JSDOM } = createRequire(path.join(ROOT, 'frontend/react-neko-chat/package.json'))('jsdom');
const { jsPartPaths } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));

const PARTS_DIR = path.join(ROOT, 'static/app/app-react-chat-window');
const CHAT_HTML = fs.readFileSync(path.join(ROOT, 'templates/chat.html'), 'utf8').replace(/\r\n/g, '\n');
const ADAPTER_JS = fs.readFileSync(path.join(ROOT, 'static/app/app-chat-adapter.js'), 'utf8').replace(/\r\n/g, '\n');
const OVERLAY_HTML = (() => {
  const { document } = new JSDOM(CHAT_HTML).window;
  return document.getElementById('react-chat-window-overlay').outerHTML;
})();

const flush = async () => {
  for (let i = 0; i < 30; i += 1) await Promise.resolve();
};

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function installManualClock(w) {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const add = (fn, delay) => {
    const id = nextId;
    nextId += 1;
    timers.set(id, { at: now + Math.max(0, Number(delay) || 0), fn });
    return id;
  };
  w.setTimeout = add;
  w.clearTimeout = (id) => timers.delete(id);
  w.requestAnimationFrame = (fn) => add(() => fn(now), 16);
  w.cancelAnimationFrame = (id) => timers.delete(id);
  w.setInterval = () => -1;
  w.clearInterval = () => {};
  return {
    async advance(ms) {
      const end = now + ms;
      await flush();
      for (;;) {
        const due = [...timers.entries()]
          .filter(([, entry]) => entry.at <= end)
          .sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
        if (!due) break;
        timers.delete(due[0]);
        now = Math.max(now, due[1].at);
        due[1].fn();
        await flush();
      }
      now = end;
    },
  };
}

async function createHostPage(t, options = {}) {
  const {
    sameWindow = true,
    initialMinimized = false,
    web = false,
    bodyClass = web ? '' : 'electron-chat-window subtitle-web-host',
    dataInitialMode = '',
    adapter = false,
    desktopHost = null,
    barrier = null,
  } = options;

  const initialAttr = dataInitialMode ? ` data-initial-chat-surface-mode="${dataInitialMode}"` : '';
  const dom = new JSDOM(
    `<!doctype html><html><head></head><body class="${bodyClass}"${initialAttr}>${OVERLAY_HTML}</body></html>`,
    { url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only', pretendToBeVisual: true }
  );
  const w = dom.window;
  t.after(() => w.close());
  if (w.document.readyState !== 'complete') {
    await new Promise((resolve) => w.addEventListener('load', resolve, { once: true }));
  }

  const page = {
    w,
    log: [],
    warnings: [],
    errors: [],
    modes: [],
    fits: [],
    openedCount: 0,
    galgameFetches: 0,
    props: null,
    view: { x: 800, y: 700, width: initialMinimized ? 92 : 446, height: initialMinimized ? 92 : 74 },
  };
  page.clock = installManualClock(w);
  page.shell = w.document.getElementById('react-chat-window-shell');
  page.overlay = w.document.getElementById('react-chat-window-overlay');

  if (!web && sameWindow) {
    w.__NEKO_SAME_WINDOW_CHAT__ = { enabled: true, initialMinimized };
    w.__nekoSameWindowChat = {
      enabled: true,
      getBounds: () => ({ ...page.view }),
      getWorkArea: () => ({ x: 0, y: 0, width: 1920, height: 1040 }),
      cancelInitialMinimized() {
        page.log.push('cancelInitialMinimized');
        w.__NEKO_SAME_WINDOW_CHAT__ = { ...w.__NEKO_SAME_WINDOW_CHAT__, initialMinimized: false };
      },
      prepareExpand() {
        page.log.push('prepareExpand');
        page.view = { x: page.view.x, y: page.view.y, width: 446, height: 74 };
      },
      setBounds(bounds) {
        page.view = { ...bounds };
      },
      fitMinimized({ reason }) {
        page.fits.push(reason);
      },
    };
  }
  if (desktopHost) {
    w.nekoDesktopHost = desktopHost;
  }
  if (barrier) {
    w.waitForStorageLocationStartupBarrier = () => barrier;
  }

  w.innerWidth = page.view.width;
  w.innerHeight = page.view.height;
  w.appState = { lanlan_name: 'Neko', gameRouteStateRevision: 0 };
  w.matchMedia = () => ({ matches: true, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
  w.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  w.NekoChatWindow = {
    mount(_root, nextProps) {
      page.props = nextProps;
      page.log.push('mount');
    },
    unmount() {},
  };
  w.console.log = () => {};
  w.console.info = () => {};
  w.console.debug = () => {};
  w.console.warn = (...args) => page.warnings.push(args.map(String).join(' '));
  w.console.error = (...args) => page.errors.push(args.map(String).join(' '));
  w.addEventListener('error', (event) => {
    event.preventDefault();
    page.errors.push(String((event.error && event.error.stack) || event.message));
  });
  t.after(() => assert.deepEqual(page.errors, []));

  w.addEventListener('react-chat-window:opened', () => {
    page.openedCount += 1;
  });
  w.addEventListener('react-chat-window:chat-surface-mode-change', (event) => {
    page.modes.push(event.detail.mode);
  });

  // Preserve internal parts handle before resize-drag-and-api.js deletes the global.
  page.parts = w.__appReactChatWindowParts = {};
  if (adapter) {
    w.eval(ADAPTER_JS);
  }
  for (const partPath of jsPartPaths(PARTS_DIR)) {
    w.eval(fs.readFileSync(partPath, 'utf8'));
  }
  page.parts.waitForAssistantBubblesFlushed = () => Promise.resolve();
  page.parts.fetchPendingIcebreakerGalgameHandoffOrLatest = () => {
    page.galgameFetches += 1;
  };
  page.parts.state.galgameModeEnabled = true;

  await flush();
  return page;
}

test('6-way out-of-order concurrent openWindow during bootPromise upgrades monotonically and mounts once', async (t) => {
  const page = await createHostPage(t, { sameWindow: true, initialMinimized: true });
  const gate = deferred();
  page.parts.ensureBundleLoaded = () => gate.promise;

  // Out-of-order concurrent calls across all 6+ sources while bootPromise is pending.
  const p1 = page.w.reactChatWindowHost.openWindow({ auto: true, source: 'auto' });
  const p2 = page.w.reactChatWindowHost.openWindow({ source: 'interpage' });
  const p3 = page.w.reactChatWindowHost.openWindow({ source: 'nekopower-ask' });
  const p4 = page.w.reactChatWindowHost.openWindow({ source: 'theater', desiredCompactState: 'input' });
  const p5 = page.w.reactChatWindowHost.openWindow({ auto: true }); // lower priority auto must NOT downgrade
  const p6 = page.w.reactChatWindowHost.openWindow({ source: 'audio' }); // priority 3 < theater 4 must NOT downgrade
  const p7 = page.w.reactChatWindowHost.openWindow({ source: 'tutorial' }); // priority 5 > theater 4

  assert.equal(p1, p2);
  assert.equal(p2, p3);
  assert.equal(p3, p4);
  assert.equal(p4, p5);
  assert.equal(p5, p6);
  assert.equal(p6, p7);

  const midState = page.w.reactChatWindowHost.getLaunchCoordinatorState();
  assert.equal(midState.bootPhase, 'booting');
  assert.equal(midState.pendingIntent.source, 'tutorial');
  assert.equal(midState.pendingIntent.priority, 5);
  assert.equal(midState.pendingIntent.requireExpanded, true);
  assert.equal(midState.pendingIntent.desiredCompactState, 'input');
  assert.equal(midState.pendingIntent.mergeCount, 7);

  gate.resolve();
  await p1;
  await flush();

  assert.equal(page.log.filter((entry) => entry === 'mount').length, 1);
  assert.equal(page.w.reactChatWindowHost.getChatSurfaceMode(), 'compact');
  assert.equal(page.props.compactChatState, 'input');
  assert.deepEqual(page.log.filter((entry) => entry !== 'mount'), ['cancelInitialMinimized', 'prepareExpand']);
  assert.deepEqual(page.fits, []);
  assert.equal(page.openedCount, 1);
  assert.equal(page.galgameFetches, 1);
  assert.equal(page.w.reactChatWindowHost.getLaunchCoordinatorState().bootPhase, 'ready');
});

test('reloaded folded ball beaten by theater open expands straight to bar with input state and ignores late auto', async (t) => {
  const page = await createHostPage(t, { sameWindow: true, initialMinimized: true });
  const gate = deferred();
  page.parts.ensureBundleLoaded = () => gate.promise;

  // Scenario #2: adapter auto + theater input + legacy _tryAutoOpen race during bootPromise.
  const bootA = page.w.reactChatWindowHost.openWindow({ auto: true, source: 'auto' });
  const bootB = page.w.reactChatWindowHost.openWindow({ source: 'theater', desiredCompactState: 'input' });
  const bootC = page.w.reactChatWindowHost.openWindow({ auto: true });
  assert.equal(bootA, bootB);
  assert.equal(bootB, bootC);

  gate.resolve();
  await bootA;
  await page.clock.advance(200);

  // Expanded straight as bar with input box; zero detour through ball.
  assert.equal(page.log.filter((entry) => entry === 'mount').length, 1);
  assert.equal(page.w.reactChatWindowHost.getChatSurfaceMode(), 'compact');
  assert.equal(page.shell.classList.contains('is-minimized'), false);
  assert.equal(page.props.compactChatState, 'input');
  assert.equal(page.view.width, 446);
  assert.deepEqual(page.fits, []);
  assert.deepEqual(page.modes, ['compact']);
  assert.equal(page.galgameFetches, 1);

  // Late _tryAutoOpen({ auto: true }) after bootPhase === 'ready' is strictly an idempotent no-op.
  const mountsBefore = page.log.length;
  const lateResult = await page.w.reactChatWindowHost.openWindow({ auto: true });
  await page.clock.advance(200);
  assert.equal(lateResult.ignored, true);
  assert.equal(lateResult.reason, 'already-ready-auto');
  assert.equal(page.log.length, mountsBefore);
  assert.equal(page.w.reactChatWindowHost.getChatSurfaceMode(), 'compact');
  assert.equal(page.props.compactChatState, 'input');
  assert.equal(page.galgameFetches, 1);
});

test('audio-message lease (prio 70) blocks game (50) and idle-dock (30) auto-collapse until released', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  await page.w.reactChatWindowHost.openWindow({ source: 'user' });
  await page.clock.advance(100);
  assert.equal(page.w.reactChatWindowHost.getChatSurfaceMode(), 'compact');

  // Voice message begins recording -> acquires audio-message lease (priority 70).
  page.parts.handleAudioMessageActiveChange(true, 'recording');
  const shellState = page.w.reactChatWindowHost.getShellState();
  assert.equal(shellState.ownerLease.owner, 'audio-message');
  assert.equal(shellState.ownerLease.priority, 70);

  // Game (priority 50) and idle-dock (priority 30) collapse attempts are rejected.
  const gameLeaseResult = page.parts.shellStateMachine.acquireLease({
    owner: 'game',
    desiredPresentation: 'minimized',
    roundKey: 'round-1',
  });
  assert.equal(gameLeaseResult.ownerLease.owner, 'audio-message');
  assert.equal(gameLeaseResult.desiredPresentation, 'expanded');

  assert.equal(page.w.reactChatWindowHost.setChatSurfaceMode('minimized', { owner: 'game' }), 'compact');
  assert.equal(page.w.reactChatWindowHost.setChatSurfaceMode('minimized', { owner: 'idle-dock' }), 'compact');
  page.parts.enterIdleDock();
  assert.equal(page.w.reactChatWindowHost.getChatSurfaceMode(), 'compact');
  assert.equal(page.w.reactChatWindowHost.getState().minimized, false);

  // Explicit compact minimize button is still allowed while recording continues.
  assert.equal(
    page.w.reactChatWindowHost.setChatSurfaceMode('minimized', {
      fromCompactMinimizeButton: true,
      skipShellCollapseAnimation: true,
    }),
    'minimized'
  );
  await page.clock.advance(500);
  assert.equal(page.w.reactChatWindowHost.getState().minimized, true);

  // Expand back, release voice message lease -> now game collapse succeeds.
  assert.equal(page.w.reactChatWindowHost.setChatSurfaceMode('compact'), 'compact');
  await page.clock.advance(500);
  page.parts.handleAudioMessageActiveChange(false, 'idle');
  assert.equal(page.parts.shellStateMachine.hasLease('audio-message'), false);
  assert.equal(
    page.w.reactChatWindowHost.setChatSurfaceMode('minimized', { owner: 'game', roundKey: 'round-2' }),
    'minimized'
  );
  assert.equal(page.w.reactChatWindowHost.getState().minimized, true);
});

test('I.minimized shim and surfaceMode never split, warn on direct write, and preserve public getState().minimized', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'full' });
  const host = page.w.reactChatWindowHost;
  const I = page.parts;

  const assertZeroSplit = (expectedMode) => {
    const expectedMinimized = expectedMode === 'minimized';
    assert.equal(host.getChatSurfaceMode(), expectedMode);
    assert.equal(I.state.chatSurfaceMode, expectedMode);
    assert.equal(I.minimized, expectedMinimized);
    assert.equal(host.getState().minimized, expectedMinimized);
    assert.equal(host.getState().chatSurfaceMode, expectedMode);
    assert.equal(host.getShellState().surfaceMode, expectedMode);
    assert.equal(host.getShellState().minimized, expectedMinimized);
  };

  assertZeroSplit('full');

  // Direct shim write to I.minimized = true routes into state machine, keeps zero split, and emits dev warning.
  I.minimized = true;
  assertZeroSplit('minimized');
  assert.equal(host.getShellState().deprecatedMinimizedWriteCount, 1);
  assert.ok(page.warnings.some((msg) => msg.includes('Direct write to I.minimized is deprecated')));

  // Direct shim write to I.minimized = false restores previous restorable mode ('full').
  I.minimized = false;
  assertZeroSplit('full');
  assert.equal(host.getShellState().deprecatedMinimizedWriteCount, 2);

  // Writing I.minimized = false while already 'full' must NOT overwrite 'full' with 'compact'.
  I.minimized = false;
  assertZeroSplit('full');

  // Mutating returned getState() object does not mutate authoritative state (read-only contract).
  const snapshot = host.getState();
  snapshot.minimized = true;
  snapshot.chatSurfaceMode = 'minimized';
  assertZeroSplit('full');
});

test('Electron authoritative snapshot mode forbids local optimistic writes, enforces monotonic seq, and closes B3 first-frame gap', async (t) => {
  const dispatchedCommands = [];
  let cachedSnapshot = null;

  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => cachedSnapshot,
      dispatchCommand: async (command) => {
        dispatchedCommands.push(command);
        if (command.kind === 'get-snapshot') {
          return {
            accepted: true,
            snapshot: {
              protocolVersion: 1,
              seq: 10,
              reason: 'init',
              visible: true,
              renderActive: true,
              surfaceMode: 'compact',
              basePresentation: 'minimized',
              compactPresentation: 'minimized-self-ball',
              effectiveSurfaceMode: 'minimized',
              minimizedImplementation: 'same-window-page-ball',
              suppressions: [],
              ownerLease: null,
              activeGameRoute: null,
              hostKind: 'pet',
              initialMinimized: true,
              hostDragActive: false,
            },
          };
        }
        if (command.kind === 'request-surface-mode' && command.mode === 'compact') {
          // Simulate main process rejecting expansion (accepted: false) with authoritative snapshot (A6.2).
          return {
            accepted: false,
            reason: 'suppressed',
            snapshot: {
              protocolVersion: 1,
              seq: 12,
              reason: 'suppress-change',
              visible: false,
              renderActive: false,
              surfaceMode: 'compact',
              basePresentation: 'minimized',
              compactPresentation: 'minimized-self-ball',
              effectiveSurfaceMode: 'minimized',
              minimizedImplementation: 'external-ball-opacity-carrier',
              suppressions: ['hide-all'],
              ownerLease: null,
              activeGameRoute: null,
              hostKind: 'standalone',
              initialMinimized: false,
              hostDragActive: false,
            },
          };
        }
        return { accepted: true };
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;
  const machine = page.parts.shellStateMachine;

  assert.equal(machine.isAuthoritativeSnapshotDriven(), true);

  // Local optimistic writes MUST NOT change surfaceMode before authoritative snapshot arrives.
  assert.equal(host.getChatSurfaceMode(), 'compact');
  page.parts.minimized = true;
  assert.equal(host.getChatSurfaceMode(), 'compact', 'shim write must not optimistically mutate under Electron snapshot mode');
  assert.equal(dispatchedCommands.at(-1).kind, 'request-surface-mode');
  assert.equal(dispatchedCommands.at(-1).mode, 'minimized');

  // Boot closes B3 gap: getLatestSnapshot() is null -> invokes get-snapshot -> applies seq=10 -> sends request-open.
  await host.openWindow({ source: 'theater', desiredCompactState: 'input' });
  await flush();

  const kinds = dispatchedCommands.map((cmd) => cmd.kind);
  assert.ok(kinds.includes('get-snapshot'));
  assert.ok(kinds.includes('request-open'));
  const openCmd = dispatchedCommands.find((cmd) => cmd.kind === 'request-open');
  assert.equal(openCmd.source, 'theater');
  assert.equal(openCmd.requireExpanded, true);
  assert.equal(openCmd.desiredCompactState, 'input');
  assert.equal(host.getChatSurfaceMode(), 'minimized', 'converged from authoritative seq=10 snapshot');
  assert.equal(host.getState().minimized, true);

  // Stale seq <= 10 must be rejected.
  const staleRes = host.applyAuthoritativeSurfaceSnapshot({
    protocolVersion: 1,
    seq: 9,
    surfaceMode: 'compact',
    effectiveSurfaceMode: 'compact',
    visible: true,
    suppressions: [],
  });
  assert.equal(staleRes.applied, false);
  assert.equal(staleRes.reason, 'stale-seq');
  assert.equal(host.getChatSurfaceMode(), 'minimized');

  // Fresh seq=11 via DOM snapshot event converges immediately, supporting legacy packaged minimizedImplementation too.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 11,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      visible: true,
      renderActive: true,
      minimizedImplementation: 'external-ball-shape-carrier',
      suppressions: [],
      hostKind: 'standalone',
    },
  }));
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(host.getShellState().minimizedImplementation, 'external-ball-shape-carrier');

  // Rejected command (accepted: false) still consumes accompanying seq=12 snapshot to align renderer (A6.2).
  const reqResult = machine.requestSurfaceMode('compact', { source: 'user' });
  await reqResult.promise;
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  assert.deepEqual(host.getShellState().suppressions, ['hide-all']);
  assert.equal(host.getShellState().minimizedImplementation, 'external-ball-opacity-carrier');

  // Late auto open after bootPhase === 'ready' emits zero extra commands.
  const countBeforeLateAuto = dispatchedCommands.length;
  const lateRes = await host.openWindow({ auto: true });
  assert.equal(lateRes.ignored, true);
  assert.equal(dispatchedCommands.length, countBeforeLateAuto);
});

test('refetchGalgameOptionsAfterOpen runs strictly once per hidden -> open transition and failed mount retries cleanly', async (t) => {
  const page = await createHostPage(t, { sameWindow: true, initialMinimized: false });
  const host = page.w.reactChatWindowHost;

  // Failed first mount reverts bootPhase to 'idle' so next openWindow retries cleanly.
  const realMount = page.parts.mountWindow;
  page.parts.mountWindow = () => false;
  await host.openWindow({ source: 'user' });
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'idle');
  assert.equal(page.overlay.hidden, true);
  assert.equal(page.galgameFetches, 0);

  // Retry succeeds -> hidden -> open triggers exactly 1 galgame refetch.
  page.parts.mountWindow = realMount;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');
  assert.equal(page.overlay.hidden, false);
  assert.equal(page.galgameFetches, 1);

  // Repeated openWindow while already visible (expanded or folded ball) does NOT refetch again.
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  assert.equal(page.galgameFetches, 1);

  host.setChatSurfaceMode('minimized');
  await page.clock.advance(50);
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  assert.equal(page.galgameFetches, 1);

  // Explicit closeWindow -> hidden -> reopen triggers a fresh refetch (now 2).
  host.closeWindow();
  assert.equal(page.overlay.hidden, true);
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  assert.equal(page.galgameFetches, 2);
});
