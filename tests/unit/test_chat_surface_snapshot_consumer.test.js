'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

/**
 * Behavioral & static contract tests for WEB-PR-4:
 * - Track 1A Chat Surface Protocol v1 consumer (`bootstrap-01-surface-protocol.js`)
 * - Pet authoritative `GameRouteSync` (`static/app/game-route-sync.js`)
 * - `standalone-window-adapter.js`, `legacy-desktop-shim.js`, `game-lease-bridge.js`
 * - Theater runtime `openWindow({ source: 'theater', desiredCompactState: 'input' })`
 *   and `acquireLease('theater')` / `releaseLease('theater')`
 * - Complete removal of legacy 908+ line inline script from `templates/chat.html`
 */

const { readWebSocketSource } = require('../support/websocket-source.cjs');
const test = require('node:test');
const { expandInitDomains } = require('../support/shell-template.cjs');
const assert = require('node:assert/strict');
const { foundationScript } = require('../frontend/foundation-source.cjs');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');

const ROOT = path.resolve(__dirname, '../..');
const { JSDOM } = createRequire(path.join(ROOT, 'frontend/react-neko-chat/package.json'))('jsdom');
const {
  readMigratedPartSource,
  chatHostContext,
  initChatHostInContext,
  runMigratedPartInContext,
} = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));

const read = (relPath) => readMigratedPartSource(relPath, { repoRoot: ROOT }).replace(/\r\n/g, '\n');
const MIGRATED_INIT_EXPORTS = {
  'static/app/app-react-chat-window/yarn-ball.js': 'initYarnBall',
  'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js': 'initBootstrapSurfaceProtocol',
  'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js': 'initBootstrapShellStateMachine',
  'static/app/app-react-chat-window/bootstrap-03-launch-coordinator.js': 'initBootstrapLaunchCoordinator',
  'static/app/app-react-chat-window/bootstrap-state-and-geometry.js': 'initBootstrapStateAndGeometry',
  'static/app/app-react-chat-window/standalone-window-adapter.js': 'initStandaloneWindowAdapter',
  'static/app/app-react-chat-window/game-lease-bridge.js': 'initGameLeaseBridge',
  'static/app/app-react-chat-window/geometry-and-messages.js': 'initGeometryAndMessages',
  'static/app/app-react-chat-window/message-bundle-actions-and-prompts.js': 'initMessageBundleActionsAndPrompts',
  'static/app/app-react-chat-window/minimize-and-idle-dock.js': 'initMinimizeAndIdleDock',
  'static/app/app-react-chat-window/minimized-yarn-ball.js': 'initMinimizedYarnBall',
  'static/app/app-react-chat-window/minimized-message-preview.js': 'initMinimizedMessagePreview',
  'static/app/app-react-chat-window/same-window-host.js': 'initSameWindowHost',
  'static/app/app-react-chat-window/legacy-desktop-shim.js': 'initLegacyDesktopShim',
};
function loadChatPart(dom, relPath) {
  const initExport = MIGRATED_INIT_EXPORTS[relPath];
  if (initExport) {
    const mod = runMigratedPartInContext(relPath, dom.getInternalVMContext(), { repoRoot: ROOT });
    mod[initExport]();
    return;
  }
  dom.window.eval(read(relPath));
}
const CHAT_HTML = expandInitDomains(read('templates/chat.html'));
const INDEX_HTML = expandInitDomains(read('templates/index.html'));
const OVERLAY_HTML = (() => {
  const { document } = new JSDOM(CHAT_HTML).window;
  return document.getElementById('react-chat-window-overlay').outerHTML;
})();

const ALL_SIX_MINIMIZED_IMPLEMENTATIONS = [
  'same-window-page-ball',
  'native-wayland-self-ball',
  'external-ball-x11-dom-carrier',
  'external-ball-niri-shape-carrier',
  'external-ball-opacity-carrier',
  'external-ball-shape-carrier',
];

const flush = async () => {
  for (let i = 0; i < 30; i += 1) await Promise.resolve();
};

function installManualClock(w) {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const intervals = [];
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
  w.setInterval = (fn, delay) => {
    const entry = { id: -intervals.length - 1, fn, delay, cleared: false };
    intervals.push(entry);
    return entry.id;
  };
  w.clearInterval = (id) => {
    const entry = intervals.find((item) => item.id === id);
    if (entry) entry.cleared = true;
  };
  return {
    intervals,
    timers,
    now: () => now,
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

function makeSnapshot(overrides = {}) {
  return Object.assign(
    {
      protocolVersion: 1,
      seq: 1,
      epoch: 1,
      hostSession: 'host-session-1',
      reason: 'init',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      basePresentation: 'expanded',
      compactPresentation: 'expanded',
      effectiveSurfaceMode: 'compact',
      minimizedImplementation: 'same-window-page-ball',
      suppressions: [],
      ownerLease: null,
      activeGameRoute: null,
      bounds: { x: 100, y: 120, width: 420, height: 220 },
      workArea: { x: 0, y: 0, width: 1920, height: 1040 },
      hostBounds: { x: 0, y: 0, width: 1920, height: 1040 },
      hostKind: 'pet',
      displayId: 'primary',
      zoomFactor: 1,
      viewportRevision: 1,
      initialMinimized: false,
      hostDragActive: false,
      timestamp: 1000,
    },
    overrides,
  );
}

async function createChatPage(t, options = {}) {
  const {
    bodyClass = 'electron-chat-window neko-electron-runtime subtitle-web-host',
    desktopHost = null,
    legacyWindow = null,
    sameWindowFlag = null,
    includeGameRouteSync = true,
    activeRouteFetch = null,
  } = options;

  const dom = new JSDOM(
    `<!doctype html><html><head></head><body class="${bodyClass}">${OVERLAY_HTML}</body></html>`,
    { url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only', pretendToBeVisual: true },
  );
  const w = dom.window;
  t.after(() => w.close());
  if (w.document.readyState !== 'complete') {
    await new Promise((resolve) => w.addEventListener('load', resolve, { once: true }));
  }

  const clock = installManualClock(w);
  const errors = [];
  const fetchCalls = [];
  w.innerWidth = 446;
  w.innerHeight = 220;
  w.appState = { lanlan_name: 'Neko', gameRouteStateRevision: 0 };
  w.fetch = (url) => {
    fetchCalls.push(String(url));
    if (typeof activeRouteFetch === 'function') return activeRouteFetch(String(url));
    return Promise.resolve({ ok: true, json: () => Promise.resolve({ active: false }) });
  };
  w.matchMedia = () => ({ matches: true, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
  w.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  w.NekoChatWindow = { mount(_root, props) { page.props = props; }, unmount() {} };
  w.console.log = () => {};
  w.console.info = () => {};
  w.console.warn = () => {};
  w.console.debug = () => {};
  w.console.error = (...args) => errors.push(args.map(String).join(' '));
  w.addEventListener('error', (event) => {
    event.preventDefault();
    errors.push(String((event.error && event.error.stack) || event.message));
  });
  t.after(() => assert.deepEqual(errors, []));

  if (sameWindowFlag) {
    w.__NEKO_SAME_WINDOW_CHAT__ = sameWindowFlag;
    if (sameWindowFlag.enabled) {
      w.__nekoSameWindowChat = {
        enabled: true,
        getBounds: () => ({ x: 100, y: 120, width: 446, height: 74 }),
        getWorkArea: () => ({ x: 0, y: 0, width: 1920, height: 1040 }),
        setBounds() {},
        fitMinimized() {},
      };
    }
  }
  if (legacyWindow) {
    w.nekoChatWindow = legacyWindow;
  }
  if (desktopHost) {
    w.nekoDesktopHost = desktopHost;
  }

  const page = {
    w,
    clock,
    errors,
    fetchCalls,
    props: null,
    overlay: w.document.getElementById('react-chat-window-overlay'),
    shell: w.document.getElementById('react-chat-window-shell'),
  };

  if (includeGameRouteSync) {
    w.eval(foundationScript('game-route-sync'));
  }
  const vmContext = dom.getInternalVMContext();
  page.parts = initChatHostInContext(vmContext);
  await flush();
  return page;
}

// =====================================================================
// 1. New desktop authoritative STATE_SNAPSHOT consumer tests
// =====================================================================

test('v1 authoritative snapshot mode closes B3 via getLatestSnapshot / get-snapshot fallback, reports client-capabilities, and installs zero polling intervals', async (t) => {
  // 1A: getLatestSnapshot() is null on boot -> falls back to get-snapshot AND reports client-capabilities.
  const commandsA = [];
  const capabilities = Object.freeze({
    protocolVersion: 1,
    supportsSurfaceSnapshot: true,
    supportsWorkAreaClamp: true,
    supportsCrossWindowBus: true,
    supportsRelativeCrop: true,
    supportsHostDrag: false,
  });
  const desktopHostA = {
    chatSurface: {
      capabilities,
      getLatestSnapshot: () => null,
      dispatchCommand: async (command) => {
        commandsA.push(command);
        if (command.kind === 'get-snapshot') {
          return {
            accepted: true,
            snapshot: makeSnapshot({
              seq: 5,
              effectiveSurfaceMode: 'minimized',
              basePresentation: 'minimized',
              compactPresentation: 'minimized-self-ball',
              minimizedImplementation: 'same-window-page-ball',
              hostKind: 'pet',
            }),
          };
        }
        return { accepted: true };
      },
    },
  };
  const pageA = await createChatPage(t, { desktopHost: desktopHostA });
  assert.ok(commandsA.some((c) => c.kind === 'get-snapshot'), 'must request get-snapshot when getLatestSnapshot() is null');
  const capCmd = commandsA.find((c) => c.kind === 'client-capabilities');
  assert.ok(capCmd, 'must report client-capabilities');
  assert.equal(capCmd.protocolVersionSupported, 1);
  assert.equal(capCmd.managesOwnAutoOpen, true);
  assert.equal(capCmd.usesChatSurfaceGeometry, true);
  assert.equal(pageA.w.reactChatWindowHost.getChatSurfaceMode(), 'minimized');
  assert.equal(pageA.w.reactChatWindowHost.getShellState().lastSnapshotSeq, 5);
  assert.equal(pageA.parts.legacyDesktopShim.isWorkAreaClampActive(), false, 'must NOT install 60ms bounds polling when supportsWorkAreaClamp === true');
  assert.equal(
    pageA.clock.intervals.some((entry) => String(entry.fn).includes('checkBoundsAndSnap')),
    false,
    'zero screenX/Y workArea polling intervals in protocol v1 mode',
  );
  // Follower chat window under authoritative mode must NOT issue duplicate /api/game/route/active bootstrap fetches.
  assert.deepEqual(pageA.fetchCalls.filter((url) => url.includes('/api/game/route/')), [],
    'authoritative chat follower must not duplicate /api/game/route/active bootstrap');

  // 1B: getLatestSnapshot() already cached on boot -> hydrates synchronously WITHOUT sending redundant get-snapshot.
  const commandsB = [];
  const cachedSnap = makeSnapshot({
    seq: 8,
    effectiveSurfaceMode: 'compact',
    minimizedImplementation: 'external-ball-opacity-carrier',
    hostKind: 'standalone',
  });
  const desktopHostB = {
    chatSurface: {
      capabilities,
      getLatestSnapshot: () => cachedSnap,
      dispatchCommand: async (command) => {
        commandsB.push(command);
        return { accepted: true };
      },
    },
  };
  const pageB = await createChatPage(t, { desktopHost: desktopHostB });
  assert.equal(commandsB.some((c) => c.kind === 'get-snapshot'), false, 'cached getLatestSnapshot() must satisfy B3 without redundant get-snapshot');
  assert.equal(commandsB.some((c) => c.kind === 'client-capabilities'), true, 'still reports client-capabilities');
  assert.equal(pageB.w.reactChatWindowHost.getShellState().lastSnapshotSeq, 8);
  assert.equal(pageB.w.reactChatWindowHost.getShellState().minimizedImplementation, 'external-ball-opacity-carrier');
});

test('folding and unfolding decided by a snapshot still tells the desktop bridge, once per change and in the right order', async (t) => {
  const page = await createChatPage(t, {
    sameWindowFlag: { enabled: true },
    desktopHost: {
      chatSurface: {
        capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true, supportsWorkAreaClamp: true },
        getLatestSnapshot: () => makeSnapshot({ seq: 1 }),
        dispatchCommand: async () => ({ accepted: true }),
      },
    },
  });
  const { w, shell } = page;
  await page.clock.advance(1000);
  const log = [];
  const look = () => (shell.classList.contains('is-minimized') ? 'ball' : 'bar');
  w.__nekoSameWindowChat.prepareExpand = () => log.push(`prepareExpand while ${look()}`);
  w.addEventListener('react-chat-window:chat-surface-mode-change', (event) => {
    log.push(`${event.detail.previousMode} -> ${event.detail.mode} while ${look()}`);
  });
  let seq = 1;
  const push = async (overrides) => {
    seq += 1;
    w.dispatchEvent(new w.CustomEvent('neko:chat-surface-state-snapshot', { detail: makeSnapshot({ seq, ...overrides }) }));
    await page.clock.advance(1000);
    return log.splice(0);
  };
  const ball = {
    effectiveSurfaceMode: 'minimized', basePresentation: 'minimized', compactPresentation: 'minimized-self-ball',
  };

  assert.deepEqual(await push({}), [], 'a snapshot that changes nothing says nothing');
  assert.deepEqual(await push(ball), ['compact -> minimized while ball'], 'the bridge measures the ball as soon as it hears');
  assert.deepEqual(await push(ball), []);
  // 视图要在球还画着的时候撑回去，球在屏幕上才不跳。
  assert.deepEqual(await push({}), ['prepareExpand while ball', 'minimized -> compact while bar']);

  // 藏着的时候模式变了：先不说（桥收到会以为聊天打开了），再亮出来时补上。
  assert.deepEqual(await push({ ...ball, visible: false, suppressions: ['hide-all'] }), []);
  assert.deepEqual(await push(ball), ['compact -> minimized while ball']);

  // 模式这时已经是条了，球还画着：照样在原地钉一颗替身，条从它的位置放线。
  const rect = { left: 300, top: 40, right: 358, bottom: 98, width: 58, height: 58, x: 300, y: 40, toJSON() {} };
  w.Element.prototype.getBoundingClientRect = () => rect;
  seq += 1;
  w.dispatchEvent(new w.CustomEvent('neko:chat-surface-state-snapshot', { detail: makeSnapshot({ seq }) }));
  const pinned = w.document.querySelector('.react-chat-minimized-ghost');
  assert.ok(pinned, 'the ball stays where it was until the bar has drawn itself');
  assert.equal(pinned.style.left, '300px');
  const { x, y } = page.props.compactUnfoldFrom;
  assert.deepEqual([x, y], [329, 69]);
  await page.clock.advance(1000);
  log.length = 0;

  // 条和完整界面之间换不算收起、展开；从完整界面收起时说的是从完整界面来的。
  assert.deepEqual(await push({ surfaceMode: 'full', effectiveSurfaceMode: 'full' }), []);
  assert.deepEqual(await push(ball), ['full -> minimized while ball']);
});

test('a ball folded by a snapshot lands on the bar ball it came from, not on the corner of the shell', async (t) => {
  const page = await createChatPage(t, {
    sameWindowFlag: { enabled: true },
    desktopHost: {
      chatSurface: {
        capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true, supportsWorkAreaClamp: true },
        getLatestSnapshot: () => makeSnapshot({ seq: 1 }),
        dispatchCommand: async () => ({ accepted: true }),
      },
    },
  });
  const { w, shell } = page;
  await page.clock.advance(1000);
  w.innerWidth = 440;
  w.innerHeight = 600;
  // 条里的球在外壳的左下角下面：两处不重合，落错地方看得出来。
  // 藏着时和浏览器一样什么都量不到。
  const place = (el, x, y, w0, h0) => {
    el.getBoundingClientRect = () => {
      const [left, top, width, height] = page.overlay.hidden ? [0, 0, 0, 0] : [x, y, w0, h0];
      return { left, top, width, height, right: left + width, bottom: top + height, x: left, y: top, toJSON() {} };
    };
  };
  place(shell, 16, 100, 408, 122);
  const barBall = w.document.createElement('button');
  barBall.className = 'compact-chat-minimize-ball';
  w.document.getElementById('react-chat-window-root').appendChild(barBall);

  let seq = 1;
  const push = async (overrides) => {
    seq += 1;
    w.dispatchEvent(new w.CustomEvent('neko:chat-surface-state-snapshot', { detail: makeSnapshot({ seq, ...overrides }) }));
    await page.clock.advance(1000);
  };
  const ball = {
    effectiveSurfaceMode: 'minimized', basePresentation: 'minimized', compactPresentation: 'minimized-self-ball',
  };
  const landed = () => [shell.style.left, shell.style.top];

  // 小球的框 58，框心对着条里那颗球的球心。
  place(barBall, 20, 230, 46, 46);
  await push(ball);
  assert.ok(shell.classList.contains('is-minimized'));
  assert.deepEqual(landed(), ['14px', '224px']);

  // 展开、挪了地方再收：用这一次量到的，不用上一次的。
  await push({});
  place(barBall, 120, 330, 46, 46);
  await push(ball);
  assert.deepEqual(landed(), ['114px', '324px']);

  // 聊天藏着时被收成球：球照样在条里那颗的位置，不在视图左上角；量的时候不把聊天亮出来。
  await push({});
  await push({ visible: false, suppressions: ['hide-all'] });
  assert.equal(page.overlay.hidden, true);
  place(barBall, 220, 130, 46, 46);
  await push({ ...ball, visible: false, suppressions: ['hide-all'] });
  assert.equal(page.overlay.hidden, true);
  await push(ball);
  assert.deepEqual(landed(), ['214px', '124px']);
});

test('all 6 MinimizedImplementation values (including packaged Win/macOS external ball carriers) are accepted as first-class values', async (t) => {
  const desktopHost = {
    chatSurface: {
      capabilities: {
        protocolVersion: 1,
        supportsSurfaceSnapshot: true,
        supportsWorkAreaClamp: true,
        supportsCrossWindowBus: true,
        supportsRelativeCrop: true,
        supportsHostDrag: false,
      },
      getLatestSnapshot: () => null,
      dispatchCommand: async () => ({ accepted: true }),
    },
  };
  const page = await createChatPage(t, { desktopHost });
  const proto = page.w.nekoChatSurfaceProtocol;
  const host = page.w.reactChatWindowHost;

  let seq = 10;
  for (const impl of ALL_SIX_MINIMIZED_IMPLEMENTATIONS) {
    seq += 1;
    const isExternal = impl.startsWith('external-ball-');
    const hostKind = impl === 'same-window-page-ball' ? 'pet' : 'standalone';
    assert.equal(proto.isValidMinimizedImplementation(impl), true, `${impl} must be valid`);
    page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
      detail: makeSnapshot({
        seq,
        effectiveSurfaceMode: 'minimized',
        basePresentation: 'minimized',
        compactPresentation: isExternal ? 'minimized-external-ball' : 'minimized-self-ball',
        minimizedImplementation: impl,
        hostKind,
      }),
    }));
    assert.equal(host.getShellState().minimizedImplementation, impl, `state machine must accept ${impl}`);
    assert.equal(proto.getLatestSnapshot().minimizedImplementation, impl);
    assert.equal(host.getChatSurfaceMode(), 'minimized');
  }

  // Invalid unknown implementation must be rejected by protocol validator.
  assert.equal(proto.isValidMinimizedImplementation('invalid-carrier'), false);
  const badRes = proto.ingestSnapshot(makeSnapshot({
    seq: seq + 1,
    minimizedImplementation: 'invalid-carrier',
  }));
  assert.equal(badRes.applied, false);
  assert.equal(badRes.reason, 'invalid-snapshot');
});

test('same-window detection strictly uses hostKind !== standalone (covers pet, screen, game vs standalone) and gates standalone-window-adapter', async (t) => {
  const commands = [];
  const desktopHost = {
    chatSurface: {
      capabilities: {
        protocolVersion: 1,
        supportsSurfaceSnapshot: true,
        supportsWorkAreaClamp: true,
        supportsCrossWindowBus: true,
        supportsRelativeCrop: true,
        supportsHostDrag: false,
      },
      getLatestSnapshot: () => makeSnapshot({
        seq: 1,
        hostKind: 'pet',
        bounds: { x: 50, y: 60, width: 420, height: 200 },
      }),
      dispatchCommand: async (command) => {
        commands.push(command);
        return { accepted: true };
      },
    },
  };
  const page = await createChatPage(t, { desktopHost });
  const proto = page.w.nekoChatSurfaceProtocol;

  // All 3 hosted kinds ('pet', 'screen', 'game') are same-window; only 'standalone' is standalone.
  let seq = 1;
  for (const [hostKind, expectedSameWindow] of [
    ['pet', true],
    ['screen', true],
    ['game', true],
    ['standalone', false],
  ]) {
    seq += 1;
    assert.equal(proto.isSameWindowHostKind(hostKind), expectedSameWindow, `isSameWindowHostKind(${hostKind})`);
    page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
      detail: makeSnapshot({
        seq,
        hostKind,
        bounds: { x: 50, y: 60, width: 420, height: 220 },
      }),
    }));
    assert.equal(proto.isSameWindowHost(), expectedSameWindow, `proto.isSameWindowHost() for ${hostKind}`);
    assert.equal(page.parts.isSameWindowChatHost(), expectedSameWindow, `I.isSameWindowChatHost() for ${hostKind}`);
    assert.equal(
      page.parts.standaloneWindowAdapter.isStandaloneElectronWindow(),
      !expectedSameWindow,
      `standaloneWindowAdapter.isStandaloneElectronWindow() for ${hostKind}`,
    );

    // Trigger galgame min-height bump: ONLY 'standalone' may send request-bounds!
    commands.length = 0;
    page.w.document.body.classList.add('galgame-mode-enabled');
    page.w.dispatchEvent(new page.w.CustomEvent('react-chat-window:galgame-mode-change', { detail: { enabled: true } }));
    await flush();
    const boundsCmds = commands.filter((c) => c.kind === 'request-bounds');
    if (expectedSameWindow) {
      assert.equal(boundsCmds.length, 0, `${hostKind} hosted view must NEVER send request-bounds min-height stretch`);
    } else {
      assert.equal(boundsCmds.length, 1, 'standalone window must send request-bounds to satisfy galgame min-height');
      assert.equal(boundsCmds[0].bounds.height, 385);
      assert.equal(boundsCmds[0].clampToWorkArea, true);
    }
    page.w.document.body.classList.remove('galgame-mode-enabled');
  }
});

test('A6.2: rejected command (accepted: false) still consumes accompanying snapshot into ChatShellStateMachine', async (t) => {
  const desktopHost = {
    chatSurface: {
      capabilities: {
        protocolVersion: 1,
        supportsSurfaceSnapshot: true,
        supportsWorkAreaClamp: true,
        supportsCrossWindowBus: true,
        supportsRelativeCrop: true,
        supportsHostDrag: false,
      },
      getLatestSnapshot: () => makeSnapshot({
        seq: 20,
        visible: true,
        effectiveSurfaceMode: 'compact',
        minimizedImplementation: 'external-ball-shape-carrier',
        hostKind: 'standalone',
      }),
      dispatchCommand: async (command) => {
        if (command.kind === 'request-surface-mode') {
          return {
            accepted: false,
            reason: 'lease-blocked',
            snapshot: makeSnapshot({
              seq: 21,
              visible: false,
              renderActive: false,
              effectiveSurfaceMode: 'minimized',
              basePresentation: 'minimized',
              compactPresentation: 'minimized-external-ball',
              minimizedImplementation: 'external-ball-shape-carrier',
              suppressions: ['drawing-guess'],
              hostKind: 'standalone',
            }),
          };
        }
        return { accepted: true };
      },
    },
  };
  const page = await createChatPage(t, { desktopHost });
  const proto = page.w.nekoChatSurfaceProtocol;
  const host = page.w.reactChatWindowHost;

  assert.equal(host.getChatSurfaceMode(), 'compact');
  const reply = await proto.dispatchCommand({
    kind: 'request-surface-mode',
    mode: 'minimized',
    source: 'programmatic',
  });
  assert.equal(reply.accepted, false);
  assert.equal(host.getShellState().lastSnapshotSeq, 21, 'accepted:false snapshot must converge state machine');
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  assert.deepEqual(host.getShellState().suppressions, ['drawing-guess']);
  assert.equal(page.overlay.hidden, true);
});

// =====================================================================
// 2. Pet authoritative GameRouteSync tests (A3.2 deadlock prevention)
// =====================================================================

test('Pet GameRouteSync uploads reconcile-game-state({ active: false }) even when compact view was destroyed during /chat_full switch, reconciles empty init, and respects gameRouteStateRevision', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><head></head><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  const w = dom.window;
  t.after(() => w.close());
  const clock = installManualClock(w);
  const dispatchedCommands = [];
  let fetchResponder = () => Promise.resolve({ ok: true, json: () => Promise.resolve({ active: false }) });

  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: '', gameRouteStateRevision: 0 };
  w.fetch = () => fetchResponder();
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: {
        protocolVersion: 1,
        supportsSurfaceSnapshot: true,
        supportsWorkAreaClamp: true,
        supportsCrossWindowBus: true,
        supportsRelativeCrop: true,
        supportsHostDrag: false,
      },
      dispatchCommand: async (command) => {
        dispatchedCommands.push(command);
        return { accepted: true };
      },
    },
  };

  w.eval(foundationScript('game-route-sync'));
  const sync = w.nekoGameRouteSync;
  assert.equal(sync.getRole(), 'pet');
  assert.equal(sync.isAuthoritativeUploader(), true);
  assert.equal(sync.getState().waitingForCharacter, true, 'must wait event-driven for lanlan_name without 100ms polling');
  // Zero 100ms recursive timers; only 1 bounded 15s wait timer exists.
  assert.equal(clock.intervals.length, 0);
  assert.equal(clock.timers.size, 1);

  // Event-driven resolution via neko:config-injected triggers init fetch -> backend returns active:false -> Pet MUST force reconcile-game-state({ active: false })!
  w.appState.lanlan_name = 'Lan';
  w.dispatchEvent(new w.CustomEvent('neko:config-injected', { detail: { lanlan_name: 'Lan' } }));
  await flush();
  assert.equal(sync.getState().waitingForCharacter, false);
  assert.equal(clock.timers.size, 0, '15s timeout must be cleared once config arrives');
  assert.equal(dispatchedCommands.length, 1);
  assert.equal(dispatchedCommands[0].kind, 'reconcile-game-state');
  assert.equal(dispatchedCommands[0].active, false);

  // Scenario A3.2: drawing_guess opens -> user switches compact to /chat_full (compact destroyed!) -> drawing_guess closes on Pet's real WS -> Pet STILL sends active:false!
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'opened', gameType: 'drawing-guess', routeInstanceId: 'dg-round-1', sessionId: 'sess-1' },
  }));
  await flush();
  assert.equal(dispatchedCommands.length, 2);
  assert.equal(dispatchedCommands[1].kind, 'reconcile-game-state');
  assert.equal(dispatchedCommands[1].active, true);
  assert.equal(dispatchedCommands[1].gameType, 'drawing_guess');
  assert.equal(dispatchedCommands[1].roundKey, 'dg-round-1');

  // Compact view destroyed while user is on /chat_full; Pet alone receives closed -> must send active:false.
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'closed', gameType: 'drawing_guess', routeInstanceId: 'dg-round-1', sessionId: 'sess-1' },
  }));
  await flush();
  assert.equal(dispatchedCommands.length, 3);
  assert.equal(dispatchedCommands[2].kind, 'reconcile-game-state');
  assert.equal(dispatchedCommands[2].active, false);

  // Stale /api/game/route/active response must be dropped when gameRouteStateRevision advances mid-fetch.
  let resolveLateFetch;
  fetchResponder = () => new Promise((resolve) => { resolveLateFetch = resolve; });
  const reconcilePromise = sync.reconcileNow('reconnect');
  // Live WS advances gameRouteStateRevision before fetch settles.
  w.appState.gameRouteStateRevision += 1;
  resolveLateFetch({
    ok: true,
    json: () => Promise.resolve({ active: true, game_type: 'soccer', sdk_route_instance_id: 'stale-round' }),
  });
  await reconcilePromise;
  await flush();
  assert.equal(dispatchedCommands.length, 3, 'late stale /api/game/route/active must be rejected by gameRouteStateRevision guard');
});

test('GameRouteSync event-driven wait stops cleanly at 15s upper bound without infinite 100ms recursion', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><head></head><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  const w = dom.window;
  t.after(() => w.close());
  const clock = installManualClock(w);
  let fetchCount = 0;

  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: '', gameRouteStateRevision: 0 };
  w.fetch = () => {
    fetchCount += 1;
    return Promise.resolve({ ok: true, json: () => Promise.resolve({ active: false }) });
  };

  w.eval(foundationScript('game-route-sync'));
  assert.equal(w.nekoGameRouteSync.INIT_WAIT_TIMEOUT_MS, 15000);
  assert.equal(w.nekoGameRouteSync.getState().waitingForCharacter, true);

  await clock.advance(14999);
  assert.equal(w.nekoGameRouteSync.getState().waitingForCharacter, true);
  assert.equal(fetchCount, 0);

  await clock.advance(2);
  assert.equal(w.nekoGameRouteSync.getState().waitingForCharacter, false);
  assert.equal(clock.timers.size, 0, 'zero timers left after 15s ceiling');
  assert.equal(fetchCount, 0);

  // Late config injection after 15s still runs one-shot startup reconciliation via passive event listener (with 0 timers).
  w.appState.lanlan_name = 'xiao8';
  w.dispatchEvent(new w.Event('neko:config-injected'));
  await flush();
  assert.equal(fetchCount, 1, 'late neko:config-injected past 15s must still perform one-shot reconciliation');
  assert.equal(clock.timers.size, 0);
  // Subsequent ready event must NOT double-fetch once bootstrap completed.
  w.dispatchEvent(new w.Event('neko:config-injected'));
  await flush();
  assert.equal(fetchCount, 1);
});

// =====================================================================
// 3. Legacy desktop degradation (supportsSurfaceSnapshot !== true)
// =====================================================================

test('legacy desktop shell without supportsSurfaceSnapshot degrades cleanly to legacy-desktop-shim + game-lease-bridge', async (t) => {
  const calls = [];
  const legacyWindow = {
    getBounds: () => Promise.resolve({ x: 10, y: 20, width: 420, height: 220 }),
    setBounds: (x, y, width, height) => calls.push(['setBounds', x, y, width, height]),
    getWorkArea: () => Promise.resolve({ x: 0, y: 0, width: 1920, height: 1040 }),
    hide: () => calls.push(['hide']),
    show: () => calls.push(['show']),
    isIdleTargetAvailable: () => true,
    getIdleTargetAvailabilityEpoch: () => 1,
    setCompactChatBallTemporarilyHidden: (hidden) => calls.push(['ballHidden', hidden]),
  };

  const page = await createChatPage(t, {
    desktopHost: null,
    legacyWindow,
    sameWindowFlag: { enabled: false },
  });

  assert.equal(page.w.nekoChatSurfaceProtocol.isSupported(), false);
  assert.equal(page.parts.legacyDesktopShim.isActive(), true);
  assert.equal(page.parts.legacyDesktopShim.isWorkAreaClampActive(), true, 'legacy standalone window without supportsWorkAreaClamp keeps fallback clamp watcher');

  // Drawing-guess hide/restore flows seamlessly through legacy-desktop-shim.
  page.w.dispatchEvent(new page.w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'opened', gameType: 'drawing_guess', sessionId: 'dg-legacy' },
  }));
  await flush();
  assert.ok(calls.some(([name]) => name === 'hide'));

  page.w.dispatchEvent(new page.w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'closed', gameType: 'drawing_guess', sessionId: 'dg-legacy' },
  }));
  await flush();
  assert.ok(calls.some(([name]) => name === 'show'));
});

// =====================================================================
// 4. Theater runtime openWindow intent + theater lease acquire/release
// =====================================================================

test('app-theater-runtime opens chat with { source: theater, desiredCompactState: input } and acquires/releases theater lease', async (t) => {
  const dom = new JSDOM('<!doctype html><html><head></head><body></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  const w = dom.window;
  t.after(() => w.close());
  const openCalls = [];
  const leaseCalls = [];
  const surfaceModeCalls = [];
  let currentMode = 'minimized';

  w.nekoTheaterTransport = {
    MESSAGE_SCHEMA: 'theater-v2',
    createId: (prefix) => `${prefix}1`,
    createMessage: (sender, body) => Object.assign({ sender, schema: 'theater-v2' }, body),
    requestJson: async (url) => {
      if (String(url).includes('/api/theater-numeric/session/s1')) {
        return {
          ok: true,
          story_title: 'Test Story',
          participants: { player_name: 'Player', catgirl_name: 'Neko' },
          scene: { terminal: false },
          suggested_inputs: ['hi'],
          session: {
            story_package_id: 'story1',
            session_id: 's1',
            revision: 1,
            lifecycle_revision: 0,
            status: 'active',
            opening_performance: null,
            performance_history: [],
          },
        };
      }
      return { ok: true };
    },
  };
  w.reactChatWindowHost = {
    getState: () => ({ composerExternallyLocked: false, composerHiddenRequested: false, goodbyeComposerHidden: false }),
    getChatSurfaceMode: () => currentMode,
    setChatSurfaceMode: (mode) => {
      surfaceModeCalls.push({ mode, leaseCountAtCall: leaseCalls.length });
      currentMode = mode;
    },
    setViewProps() {},
    setComposerHidden() {},
    setGoodbyeComposerHidden() {},
    setOnTheaterSubmit() {},
    setOnTheaterSuggestedInputSelect() {},
    setOnTheaterEnd() {},
    openWindow: (opts) => openCalls.push(opts),
    acquireLease: (lease) => leaseCalls.push(['acquire', lease]),
    releaseLease: (owner, opts) => leaseCalls.push(['release', owner, opts]),
  };
  w.sessionStorage.setItem('neko.theater.numeric.v2.capsule-pointer.v1', JSON.stringify({
    story_id: 'story1',
    session_id: 's1',
    chat_surface_mode: 'minimized',
  }));

  w.eval(flatDomainScript('static/app/app-theater-runtime.js'));
  await flush();

  assert.equal(openCalls.length, 1);
  assert.deepEqual({ ...openCalls[0] }, { source: 'theater', desiredCompactState: 'input' });
  assert.ok(leaseCalls.some(([kind, lease]) => kind === 'acquire' && lease.owner === 'theater' && lease.desiredPresentation === 'expanded'));

  // clear() must release the theater lease BEFORE restoring chat surface mode back to minimized.
  w.nekoTheaterRuntime.clear('test-done');
  const releaseIndex = leaseCalls.findIndex(([kind, owner]) => kind === 'release' && owner === 'theater');
  assert.ok(releaseIndex >= 0, 'clear() must release theater lease');
  assert.equal(surfaceModeCalls.length, 1);
  assert.equal(surfaceModeCalls[0].mode, 'minimized');
  assert.ok(surfaceModeCalls[0].leaseCountAtCall > releaseIndex, 'releaseLease(theater) must happen before restoreChatSurfaceMode');
});

// =====================================================================
// 5. Static guardrails (zero legacy polling/scripts in templates, zero hostKind === 'pet')
// =====================================================================

test('templates/chat.html and templates/index.html have zero legacy inline polling/state scripts and production files never hardcode hostKind === pet', () => {
  for (const forbidden of [
    '_gameRestoreTimer',
    '_drawingGuessChatHiddenSnap',
    '_drawingGuessChatHideActive',
    'syncGameWindowStateOnInit',
    'checkBoundsAndSnap',
    'setInterval(',
    'window.screenX',
    "getElementById('neko-resize-handle')",
    'collapseChat(',
    'expandChat(',
    'neko:screenshot-result',
    'addScreenshotToList',
  ]) {
    assert.equal(CHAT_HTML.includes(forbidden), false, `templates/chat.html must not contain legacy token: ${forbidden}`);
  }

  assert.equal(INDEX_HTML.includes('syncGameWindowStateOnInit'), false, 'templates/index.html must not contain duplicated syncGameWindowStateOnInit');
  assert.ok(INDEX_HTML.includes('data-init-domain="game-route-sync"'));
  assert.ok(CHAT_HTML.includes('data-init-domain="game-route-sync"'));

  // Cross-repo convention V3-6: never hardcode `hostKind === 'pet'`.
  const guardedFiles = [
    'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js',
    'static/app/app-react-chat-window/game-lease-bridge.js',
    'static/app/app-react-chat-window/standalone-window-adapter.js',
    'static/app/app-react-chat-window/legacy-desktop-shim.js',
    'static/app/app-react-chat-window/resize-drag-and-api.js',
    'static/app/game-route-sync.js',
  ];
  for (const relPath of guardedFiles) {
    const srcWithoutComments = read(relPath)
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/(^|[^:\\])\/\/[^\n]*/g, '$1');
    assert.equal(/hostKind\s*===?\s*['"]pet['"]/.test(srcWithoutComments), false, `${relPath} must never hardcode hostKind === 'pet'`);
  }
});

test('Electron Pet host (index.html with __NEKO_IS_ELECTRON_PET__) uploads reconcile-game-state without claiming managesOwnAutoOpen, consuming snapshots, or mounting chat overlay', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"><div id="react-chat-window-overlay" hidden><div id="react-chat-window-shell"><div id="react-chat-window-root"></div></div></div></body></html>',
    { url: 'http://127.0.0.1:48911/', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'xiao8', gameRouteStateRevision: 0 };
  const dispatched = [];
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: {
        protocolVersion: 1,
        supportsSurfaceSnapshot: true,
        supportsWorkAreaClamp: true,
      },
      getLatestSnapshot: () => makeSnapshot({ seq: 5, visible: true, renderActive: true, hostKind: 'pet' }),
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return {
          accepted: true,
          snapshot: makeSnapshot({ seq: 10, visible: true, renderActive: true, surfaceMode: 'compact', hostKind: 'pet' }),
        };
      },
    },
  };
  w.fetch = async () => ({
    ok: true,
    json: async () => ({ active: false }),
  });

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/standalone-window-adapter.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/game-lease-bridge.js');
  const machine = chatHostContext(dom.getInternalVMContext()).shellStateMachine;
  const machineSnapshotEvents = [];
  machine.subscribe((ev) => {
    if (ev && ev.kind === 'authoritative-snapshot') machineSnapshotEvents.push(ev);
  });

  w.nekoChatSurfaceProtocol.connect();
  const standaloneInitResult = w.nekoStandaloneWindowAdapter.init();
  w.nekoGameLeaseBridge.init();
  w.eval(foundationScript('game-route-sync'));
  await flush();

  // Also simulate an unsolicited STATE_SNAPSHOT DOM event arriving on Pet.
  w.dispatchEvent(new w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: makeSnapshot({ seq: 11, visible: true, renderActive: true, hostKind: 'pet' }),
  }));
  await flush();

  assert.equal(standaloneInitResult, false, 'standalone-window-adapter init() must bail on Electron Pet host');
  assert.equal(Object.prototype.hasOwnProperty.call(w, '__nekoChatMinH'), false, 'Pet host must not define __nekoChatMinH');
  assert.equal(dispatched.some((c) => c.kind === 'client-capabilities'), false, 'Pet host must not claim managesOwnAutoOpen');
  assert.equal(dispatched.some((c) => c.kind === 'get-snapshot'), false, 'Pet host must not pull chat surface snapshots into Pet overlay');
  assert.equal(w.nekoStandaloneWindowAdapter.isStandaloneElectronWindow(), false);
  assert.equal(w.document.getElementById('react-chat-window-overlay').hidden, true);
  assert.equal(machine.getState().lastSnapshotSeq, -1, 'Pet shellStateMachine must never ingest chat snapshots');
  assert.equal(machine.getState().visible, false, 'Pet shellStateMachine must stay hidden');
  assert.equal(machine.getState().authoritativeSnapshotActive, false);
  assert.equal(w.nekoChatSurfaceProtocol.getStatus().lastSeenSeq, -1, 'Pet surfaceProtocol must not cache command-reply snapshots');
  assert.equal(machineSnapshotEvents.length, 0, 'Pet must fire zero authoritative-snapshot DOM reconcile callbacks');
  assert.equal(
    dispatched.filter((c) => c.kind === 'reconcile-game-state' && c.active === false).length,
    1,
    'Pet GameRouteSync must still upload reconcile-game-state({ active: false }) via chatSurface.dispatchCommand'
  );
});

test('GameRouteSync does not send active:false on HTTP 5xx/4xx transient failure, and reconciles once valid JSON returns', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>',
    { url: 'http://127.0.0.1:48911/', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'xiao8', gameRouteStateRevision: 0 };

  const dispatched = [];
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true };
      },
    },
  };

  let fetchResponse = { ok: false, status: 503, json: async () => ({ error: 'unavailable' }) };
  w.fetch = async () => fetchResponse;

  w.eval(foundationScript('game-route-sync'));
  await flush();

  assert.equal(
    dispatched.length,
    0,
    'HTTP 503 must NOT send reconcile-game-state({ active: false }) and clobber an active game'
  );

  // Subsequent valid JSON response with { active: false } DOES trigger A3.2 reconciliation.
  fetchResponse = { ok: true, status: 200, json: async () => ({ active: false }) };
  await w.nekoGameRouteSync.reconcileNow('reconnect');
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].kind, 'reconcile-game-state');
  assert.equal(dispatched[0].active, false);
});

test('surfaceProtocol stays synchronized with ChatShellStateMachine when machine ingests reply snapshots directly (before DOM broadcast)', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body class="electron-chat-window neko-electron-runtime"><div id="react-chat-window-overlay" hidden></div></body>',
    { url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  const seq1 = makeSnapshot({ seq: 1, hostKind: 'standalone', surfaceMode: 'compact', effectiveSurfaceMode: 'compact' });
  const seq2 = makeSnapshot({ seq: 2, hostKind: 'pet', surfaceMode: 'compact', effectiveSurfaceMode: 'minimized' });

  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true, supportsWorkAreaClamp: true },
      getLatestSnapshot: () => seq1,
      dispatchCommand: async (cmd) => {
        if (cmd.kind === 'request-surface-mode') {
          return { accepted: true, snapshot: seq2 };
        }
        return { accepted: true, snapshot: seq1 };
      },
    },
  };

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');

  const proto = w.nekoChatSurfaceProtocol;
  const machine = chatHostContext(dom.getInternalVMContext()).shellStateMachine;
  const receivedSeqs = [];
  const unsubscribe = proto.subscribe((snap) => receivedSeqs.push(snap.seq));
  proto.connect();
  await flush();

  assert.equal(proto.getHostKind(), 'standalone');
  assert.equal(proto.isSameWindowHost(), false);

  // Advance machine directly via requestSurfaceMode reply (seq=2, hostKind='pet').
  const req = machine.requestSurfaceMode('minimized');
  await req.promise;

  assert.equal(machine.getState().lastSnapshotSeq, 2);
  assert.equal(machine.getState().hostKind, 'pet');
  assert.equal(proto.getHostKind(), 'pet', 'surfaceProtocol.getHostKind() must stay synced with machine');
  assert.equal(proto.isSameWindowHost(), true, 'surfaceProtocol.isSameWindowHost() must reflect pet hostKind');
  assert.equal(proto.getLatestSnapshot().seq, 2, 'surfaceProtocol.getLatestSnapshot() must advance to seq=2');
  assert.deepEqual(receivedSeqs, [2], 'surfaceProtocol.subscribe() must receive seq=2 from machine sync');

  // Subsequent DOM broadcast for seq=2 must be deduplicated cleanly (no duplicate notification).
  w.dispatchEvent(new w.CustomEvent('neko:chat-surface-state-snapshot', { detail: seq2 }));
  assert.deepEqual(receivedSeqs, [2]);

  // Verify destroy() alone unsubscribes from machine (without calling unsubscribe() first)
  // so seq=3 neither invokes proto listeners nor mutates destroyed proto cache.
  proto.destroy();
  const seq3 = makeSnapshot({ seq: 3, hostKind: 'screen', surfaceMode: 'compact', effectiveSurfaceMode: 'compact' });
  machine.applyAuthoritativeSnapshot(seq3);
  assert.deepEqual(receivedSeqs, [2]);
  assert.equal(proto.getStatus().lastSeenSeq, 2, 'destroyed surfaceProtocol must not advance lastSeenSeq');
  unsubscribe();
});

test('standalone-window-adapter falls back to legacy getBounds/setBounds when main rejects request-bounds with unsupported-sender-role (full-chat)', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body class="electron-chat-window neko-electron-runtime" data-chat-host-kind="full"><div id="react-chat-window-overlay"><div id="react-chat-window-shell"></div></div></body>',
    { url: 'http://127.0.0.1:48911/chat_full', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  const dispatched = [];
  const legacySetBounds = [];
  let currentLegacyBounds = { x: 120, y: 140, width: 420, height: 260 };

  w.nekoChatWindow = {
    getBounds: async () => ({ ...currentLegacyBounds }),
    setBounds: (x, y, width, height) => {
      legacySetBounds.push({ x, y, width, height });
      currentLegacyBounds = { x, y, width, height };
    },
  };
  const standaloneSnap = makeSnapshot({
    seq: 4,
    hostKind: 'standalone',
    surfaceMode: 'full',
    effectiveSurfaceMode: 'full',
    bounds: { x: 120, y: 140, width: 420, height: 260 },
  });
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true, supportsWorkAreaClamp: true },
      getLatestSnapshot: () => standaloneSnap,
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        if (cmd.kind === 'request-bounds') {
          return { accepted: false, reason: 'unsupported-sender-role', snapshot: standaloneSnap };
        }
        return { accepted: true, snapshot: standaloneSnap };
      },
    },
  };

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/standalone-window-adapter.js');
  w.nekoChatSurfaceProtocol.connect();
  w.nekoStandaloneWindowAdapter.init();
  await flush();

  w.document.body.classList.add('galgame-mode-enabled');
  w.dispatchEvent(new w.Event('react-chat-window:galgame-mode-change'));
  await flush();

  assert.equal(dispatched.filter((c) => c.kind === 'request-bounds').length, 1);
  assert.equal(legacySetBounds.length, 1, 'unsupported-sender-role must fall back to legacy setBounds');
  assert.deepEqual(legacySetBounds[0], { x: 120, y: 140, width: 420, height: 385 });

  // Collapsed 88x88 standalone window (<= ELECTRON_COLLAPSED_MAX_SIZE=90) must still be guarded on fallback.
  currentLegacyBounds = { x: 120, y: 140, width: 88, height: 88 };
  w.document.body.classList.add('composer-has-attachments');
  w.dispatchEvent(new w.Event('react-chat-window:composer-attachments-change'));
  await flush();
  assert.equal(legacySetBounds.length, 1, '88x88 collapsed window must not be stretched on fallback');
});

test('GameRouteSync invalidates in-flight bootstrap fetch when an external opened event arrives (even without gameRouteStateRevision bump)', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'xiao8', gameRouteStateRevision: 0 };

  let resolveBootstrapFetch = null;
  w.fetch = () => new Promise((resolve) => { resolveBootstrapFetch = resolve; });

  const dispatched = [];
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true };
      },
    },
  };

  w.eval(foundationScript('game-route-sync'));
  assert.ok(resolveBootstrapFetch, 'startup bootstrap fetch should be in flight');

  // WS reconnect reconciliation reports an active game WITHOUT bumping gameRouteStateRevision.
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'opened', gameType: 'soccer', routeInstanceId: 'r-ws-1', sessionId: 's-ws-1' },
  }));
  await flush();
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].active, true);
  assert.equal(dispatched[0].roundKey, 'r-ws-1');

  // Now the older startup bootstrap response arrives with { active: false } -> MUST be dropped!
  resolveBootstrapFetch({ ok: true, json: async () => ({ active: false }) });
  await flush();
  assert.equal(
    dispatched.length,
    1,
    'delayed inactive bootstrap response must never send active:false over a newer opened event'
  );
});

test('legacy standalone chat toggles .neko-e-collapsed during 83x83 shrink without changing React surfaceMode, and preserves original bounds across rapid Game A -> Game B', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body class="electron-chat-window neko-electron-runtime"><div id="react-chat-window-overlay"><div id="react-chat-window-shell"></div></div></body>',
    { url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  const clock = installManualClock(w);
  const shell = w.document.getElementById('react-chat-window-shell');
  let bounds = { x: 200, y: 180, width: 420, height: 500 };
  const events = [];

  w.nekoChatWindow = {
    getBounds: async () => ({ ...bounds }),
    setBounds: (x, y, width, height) => {
      bounds = { x, y, width, height };
      events.push(['setBounds', x, y, width, height]);
    },
    getWorkArea: async () => ({ x: 0, y: 0, width: 1920, height: 1040 }),
    isIdleTargetAvailable: () => true,
    getIdleTargetAvailabilityEpoch: () => 1,
  };

  let currentMode = 'compact';
  w.reactChatWindowHost = {
    isMounted: () => true,
    getChatSurfaceMode: () => currentMode,
    getPendingChatSurfaceMode: () => null,
    setChatSurfaceMode: (mode) => {
      currentMode = mode;
      events.push(['setSurfaceMode', mode]);
    },
  };

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/legacy-desktop-shim.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/game-lease-bridge.js');
  w.nekoLegacyDesktopShim.init();
  w.nekoGameLeaseBridge.init();

  // Game A opens: standalone window shrinks to 83x83 and marks .neko-e-collapsed (keeping React surfaceMode intact).
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'opened', gameType: 'soccer', sessionId: 'A' },
  }));
  await flush();

  assert.equal(events.some(([k, v]) => k === 'setSurfaceMode' && v === 'minimized'), false, 'separate window must not switch React surfaceMode to minimized');
  assert.equal(shell.classList.contains('neko-e-collapsed'), true, 'standalone game collapse must toggle .neko-e-collapsed on shell');
  assert.deepEqual(bounds, { x: 0, y: 1040 - 83, width: 83, height: 83 });

  // Game A closes (starts 100ms restore timer at temporary 83x83), then Game B opens at 40ms (< 100ms).
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', { detail: { action: 'closed' } }));
  await clock.advance(40);
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'opened', gameType: 'soccer', sessionId: 'B' },
  }));
  await flush();
  assert.equal(shell.classList.contains('neko-e-collapsed'), true);

  // Game B closes and 100ms timer completes -> original 420x500 expanded bounds and shell class restored (NOT stuck at 83x83).
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', { detail: { action: 'closed' } }));
  await clock.advance(120);
  assert.equal(shell.classList.contains('neko-e-collapsed'), false);
  assert.deepEqual(bounds, { x: 200, y: 180, width: 420, height: 500 }, 'rapid Game A -> Game B must preserve original expanded bounds');
});

test('Pure Web full-mode async collapse tracks ownership across .is-collapsing animation, restores full on close, and keeps drawing_guess uncollapsed', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body><div id="react-chat-window-overlay"><div id="react-chat-window-shell"></div></div></body>',
    { url: 'http://127.0.0.1:48911/', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  const clock = installManualClock(w);
  const shell = w.document.getElementById('react-chat-window-shell');
  const modeCalls = [];
  let logicalMode = 'full';

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/legacy-desktop-shim.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/game-lease-bridge.js');

  const machine = chatHostContext(dom.getInternalVMContext()).shellStateMachine;
  machine.requestSurfaceMode('full');

  // Simulate Pure Web full -> minimized 420ms animation: logicalMode stays 'full' while .is-collapsing is set.
  w.reactChatWindowHost = {
    isMounted: () => true,
    getChatSurfaceMode: () => logicalMode,
    getPendingChatSurfaceMode: () => null,
    setChatSurfaceMode: (nextMode) => {
      modeCalls.push(nextMode);
      if (nextMode === 'minimized' && logicalMode === 'full') {
        shell.classList.add('is-collapsing');
        w.setTimeout(() => {
          shell.classList.remove('is-collapsing');
          shell.classList.add('is-minimized');
          logicalMode = 'minimized';
          machine.requestSurfaceMode('minimized');
        }, 420);
      } else {
        shell.classList.remove('is-collapsing', 'is-minimized');
        logicalMode = nextMode;
        machine.requestSurfaceMode(nextMode);
      }
    },
  };
  w.nekoGameLeaseBridge.init();

  // Ordinary game opens in Pure Web full mode -> triggers 420ms collapse animation.
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'opened', gameType: 'soccer', sessionId: 'web-full-1' },
  }));
  assert.equal(logicalMode, 'full', 'logical mode still full during 420ms animation');
  assert.equal(shell.classList.contains('is-collapsing'), true);
  assert.equal(w.nekoGameLeaseBridge.getState().gameCollapsedHostChat, true, 'must record game ownership immediately via .is-collapsing');

  // After 420ms animation commits, closing the game must restore back to 'full'.
  await clock.advance(450);
  assert.equal(logicalMode, 'minimized');
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', { detail: { action: 'closed' } }));
  assert.equal(logicalMode, 'full', 'closing game must restore Pure Web full mode');

  // Pure Web drawing_guess opening chat must NOT fold after 2 rAFs.
  modeCalls.length = 0;
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'opened', gameType: 'drawing_guess', sessionId: 'dg-web-1' },
  }));
  w.dispatchEvent(new w.Event('react-chat-window:opened'));
  await clock.advance(100);
  assert.deepEqual(modeCalls, [], 'Pure Web drawing_guess must not fold chat on react-chat-window:opened');
});

test('reportClientCapabilities dedupes concurrent calls and retries on rejection; v2 snapshots are rejected uniformly; missing hostKind falls back cleanly to same-window', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body class="electron-chat-window neko-electron-runtime"><div id="react-chat-window-overlay" hidden></div></body>',
    { url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_SAME_WINDOW_CHAT__ = { enabled: true };
  let capAttempt = 0;
  let resolveFirstCap = null;
  const hostlessSnap = {
    protocolVersion: 1,
    seq: 1,
    visible: true,
    renderActive: true,
    surfaceMode: 'compact',
    effectiveSurfaceMode: 'compact',
    minimizedImplementation: 'same-window-page-ball',
    suppressions: [],
    ownerLease: null,
  };

  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true, supportsWorkAreaClamp: true },
      getLatestSnapshot: () => hostlessSnap,
      dispatchCommand: (cmd) => {
        if (cmd.kind === 'client-capabilities') {
          capAttempt += 1;
          if (capAttempt === 1) {
            return new Promise((resolve) => { resolveFirstCap = resolve; });
          }
          return Promise.resolve({ accepted: true, snapshot: hostlessSnap });
        }
        return Promise.resolve({ accepted: true, snapshot: hostlessSnap });
      },
    },
  };

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');

  const proto = w.nekoChatSurfaceProtocol;
  const machine = chatHostContext(dom.getInternalVMContext()).shellStateMachine;

  // Missing hostKind in snapshot must NOT fall back to state machine default 'standalone'.
  assert.equal(proto.getHostKind(), null);
  assert.equal(proto.isSameWindowHost(), true, 'missing hostKind must fall through to same-window-page-ball / __NEKO_SAME_WINDOW_CHAT__');

  // Invalid protocolVersion: 2 DOM event must be rejected by BOTH bootstrap-01 and bootstrap-02 without advancing lastSnapshotSeq.
  w.dispatchEvent(new w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: { ...hostlessSnap, protocolVersion: 2, seq: 99 },
  }));
  assert.equal(machine.getState().lastSnapshotSeq, 1, 'v2 snapshot must not advance bootstrap-02 lastSnapshotSeq');
  assert.equal(proto.getStatus().lastSeenSeq, 1);

  // Concurrent reportClientCapabilities calls share one in-flight request; rejected attempt allows retry.
  const p1 = proto.reportClientCapabilities();
  const p2 = proto.reportClientCapabilities();
  assert.equal(capAttempt, 1, 'concurrent reportClientCapabilities calls must deduplicate');
  resolveFirstCap({ accepted: false, reason: 'host-busy' });
  const [r1, r2] = await Promise.all([p1, p2]);
  assert.equal(r1.accepted, false);
  assert.equal(r2.accepted, false);
  assert.equal(proto.getStatus().capabilitiesReported, false);

  const r3 = await proto.reportClientCapabilities();
  assert.equal(capAttempt, 2, 'rejected client-capabilities must allow retry');
  assert.equal(r3.accepted, true);
  assert.equal(proto.getStatus().capabilitiesReported, true);

  const r4 = await proto.reportClientCapabilities();
  assert.equal(capAttempt, 2, 'accepted client-capabilities must not re-send');
  assert.equal(r4.alreadyReported, true);
});

test('app-theater-runtime uses backoff cooldown on rejected lease (no render storm), recovers during awaiting_player across renew+acquire failures/throws, and cancels retry on clear()', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body><div id="react-chat-window-overlay"><div id="react-chat-window-shell"></div></div></body>',
    { url: 'http://127.0.0.1:48911/', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  const clock = installManualClock(w);
  w.lanlan_config = { lanlan_name: 'xiao8' };
  w.appState = { lanlan_name: 'xiao8' };

  let acquireCount = 0;
  let renewCount = 0;
  let releaseCount = 0;
  w.nekoTheaterTransport = {
    MESSAGE_SCHEMA: 'theater-v2',
    createId: (prefix) => `${prefix}1`,
    createMessage: (sender, body) => Object.assign({ sender, schema: 'theater-v2' }, body),
    requestJson: async (url) => {
      if (String(url).includes('/api/theater-numeric/session/s-renew')) {
        return {
          ok: true,
          story_title: 'Test Story',
          participants: { player_name: 'Player', catgirl_name: 'Neko' },
          scene: { terminal: false },
          suggested_inputs: ['hi'],
          session: {
            story_package_id: 'story1',
            session_id: 's-renew',
            revision: 1,
            lifecycle_revision: 0,
            status: 'active',
            opening_performance: null,
            performance_history: [],
          },
        };
      }
      return { ok: true };
    },
  };
  w.nekoChatSurfaceProtocol = {
    isSupported: () => true,
    dispatchCommand: async (cmd) => {
      if (cmd.kind === 'renew-lease') {
        renewCount += 1;
        // 1st and 2nd renewals rejected by host to exercise recovery + clear() cancellation.
        return { accepted: false };
      }
      return { accepted: true };
    },
  };
  w.reactChatWindowHost = {
    setViewProps: () => {},
    getState: () => ({ composerExternallyLocked: false, composerHiddenRequested: false, goodbyeComposerHidden: false }),
    setComposerHidden: () => {},
    setGoodbyeComposerHidden: () => {},
    setOnTheaterSubmit: () => {},
    setOnTheaterSuggestedInputSelect: () => {},
    setOnTheaterEnd: () => {},
    getChatSurfaceMode: () => 'compact',
    setChatSurfaceMode: () => {},
    openWindow: () => {},
    acquireLease: () => {
      acquireCount += 1;
      // #1 initial acquire fails -> 5s backoff
      // #2 retry at +5s succeeds -> active + 15s renew loop
      // #3 immediate re-acquire after renew-lease rejection fails -> 5s backoff
      // #4 retry at +5s throws synchronously -> must NOT wedge in 'acquiring', enters 10s backoff
      // #5 retry at +10s succeeds -> active + 15s renew loop
      // #6 immediate re-acquire after 2nd renew-lease rejection fails -> enters backoff, then cancelled by clear()
      if (acquireCount === 4) {
        throw new Error('bridge_temporarily_unavailable');
      }
      const accepted = acquireCount === 2 || acquireCount === 5;
      return {
        accepted: false,
        delegatedToHost: true,
        promise: Promise.resolve({ accepted }),
      };
    },
    releaseLease: () => {
      releaseCount += 1;
      return { accepted: true };
    },
  };

  w.sessionStorage.setItem('neko.theater.numeric.v2.capsule-pointer.v1', JSON.stringify({
    story_id: 'story1',
    session_id: 's-renew',
    chat_surface_mode: 'compact',
  }));
  w.eval(flatDomainScript('static/app/app-theater-runtime.js'));
  await flush();

  const activeIntervals = () => clock.intervals.filter((item) => !item.cleared);

  // 1st acquire was rejected -> enters 5s backoff, renewal loop NOT started.
  assert.equal(acquireCount, 1);
  assert.equal(activeIntervals().length, 0, 'rejected acquireLease must not start renewal loop');

  // Rapid renders/refreshes during 5s backoff cooldown must NOT trigger command storms.
  for (let i = 0; i < 5; i += 1) {
    w.nekoTheaterRuntime.refresh();
  }
  await flush();
  assert.equal(acquireCount, 1, 'repeated renders during backoff cooldown must not storm acquire-lease');

  // Even with ZERO renders (awaiting_player), 5s backoff timer automatically retries and succeeds.
  await clock.advance(5000);
  assert.equal(acquireCount, 2, 'backoff timer must automatically retry acquireLease');
  assert.equal(activeIntervals().length, 1, 'confirmed acquireLease must start renewal interval');

  // Trigger renewal -> host rejects -> immediate re-acquire #3 fails -> enters 5s backoff.
  activeIntervals()[0].fn();
  await flush();
  assert.equal(renewCount, 1);
  assert.equal(acquireCount, 3, 'rejected renew-lease must attempt immediate re-acquire');
  assert.equal(activeIntervals().length, 0, 'failed re-acquire must keep renewal stopped while backing off');

  // +5s retry #4 throws synchronously -> must NOT wedge in acquiring, schedules 10s exponential backoff.
  await clock.advance(5000);
  assert.equal(acquireCount, 4);
  assert.equal(activeIntervals().length, 0);

  // +5s (only half of 10s backoff) -> no retry yet.
  await clock.advance(5000);
  assert.equal(acquireCount, 4, 'exponential backoff must wait 10s before attempt #5');

  // +5s (full 10s backoff elapsed) -> attempt #5 succeeds and restores renewal loop!
  await clock.advance(5000);
  assert.equal(acquireCount, 5, 'retry must continue during awaiting_player until confirmed recovery');
  assert.equal(activeIntervals().length, 1, 'recovered lease must restart renewal interval');

  // Trigger 2nd renewal failure -> immediate re-acquire #6 fails -> enters backoff; clear() cancels ALL timers.
  activeIntervals()[0].fn();
  await flush();
  assert.equal(renewCount, 2);
  assert.equal(acquireCount, 6);
  assert.equal(activeIntervals().length, 0);

  w.nekoTheaterRuntime.clear('done');
  await clock.advance(60000);
  assert.equal(acquireCount, 6, 'clear() must cancel pending backoff retry timer');
  assert.equal(activeIntervals().length, 0, 'clear() must stop renewal interval');
  assert.equal(releaseCount, 1, 'clear() from backoff must still send idempotent releaseLease so no prior host lease leaks');
});

test('app-theater-runtime sends idempotent releaseLease on clear() when compactState upgrade (default -> input) fails into backoff', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body><div id="react-chat-window-overlay"><div id="react-chat-window-shell"></div></div></body>',
    { url: 'http://127.0.0.1:48911/', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  const clock = installManualClock(w);
  w.lanlan_config = { lanlan_name: 'xiao8' };
  w.appState = { lanlan_name: 'xiao8' };

  let externallyLocked = true;
  const acquired = [];
  const released = [];
  w.nekoTheaterTransport = {
    MESSAGE_SCHEMA: 'theater-v2',
    createId: (prefix) => `${prefix}1`,
    createMessage: (sender, body) => Object.assign({ sender, schema: 'theater-v2' }, body),
    requestJson: async (url) => {
      if (String(url).includes('/api/theater-numeric/session/s-orphan')) {
        return {
          ok: true,
          story_title: 'Test Story',
          participants: { player_name: 'Player', catgirl_name: 'Neko' },
          scene: { terminal: false },
          suggested_inputs: ['hi'],
          session: {
            story_package_id: 'story1',
            session_id: 's-orphan',
            revision: 1,
            lifecycle_revision: 0,
            status: 'active',
            opening_performance: null,
            performance_history: [],
          },
        };
      }
      return { ok: true };
    },
  };
  w.nekoChatSurfaceProtocol = {
    isSupported: () => true,
    dispatchCommand: async () => ({ accepted: true }),
  };
  w.reactChatWindowHost = {
    setViewProps: () => {},
    getState: () => ({ composerExternallyLocked: externallyLocked, composerHiddenRequested: false, goodbyeComposerHidden: false }),
    setComposerHidden: () => {},
    setGoodbyeComposerHidden: () => {},
    setOnTheaterSubmit: () => {},
    setOnTheaterSuggestedInputSelect: () => {},
    setOnTheaterEnd: () => {},
    getChatSurfaceMode: () => 'compact',
    setChatSurfaceMode: () => {},
    openWindow: () => {},
    acquireLease: (opts) => {
      acquired.push({ leaseId: opts.leaseId, desiredCompactState: opts.desiredCompactState });
      // 'default' lease succeeds on host; subsequent 'input' upgrade transiently fails -> enters backoff!
      const accepted = opts.desiredCompactState === 'default';
      return {
        accepted: false,
        delegatedToHost: true,
        promise: Promise.resolve({ accepted }),
      };
    },
    releaseLease: (owner, opts) => {
      released.push({ owner, leaseId: opts && opts.leaseId });
      return { accepted: true };
    },
  };

  w.sessionStorage.setItem('neko.theater.numeric.v2.capsule-pointer.v1', JSON.stringify({
    story_id: 'story1',
    session_id: 's-orphan',
    chat_surface_mode: 'compact',
  }));
  w.eval(flatDomainScript('static/app/app-theater-runtime.js'));
  await flush();
  assert.deepEqual(acquired, [{ leaseId: 'theater:s-orphan', desiredCompactState: 'default' }]);

  // External lock releases -> compactState upgrades from 'default' to 'input', which fails into 'backoff'.
  externallyLocked = false;
  w.nekoTheaterRuntime.refresh();
  await flush();
  assert.equal(acquired.length, 2);
  assert.equal(acquired[1].desiredCompactState, 'input');

  // Exiting theater while in 'backoff' MUST still send idempotent releaseLease to clear the earlier 'default' lease!
  w.nekoTheaterRuntime.clear('done');
  await clock.advance(60000);
  assert.deepEqual(released, [{ owner: 'theater', leaseId: 'theater:s-orphan' }]);
  assert.equal(acquired.length, 2, 'clear() must also stop pending backoff retries');
});

test('standalone-window-adapter keeps standalone min-height sizing when authoritative snapshot omits hostKind', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body class="electron-chat-window neko-electron-runtime"><div id="react-chat-window-overlay"><div id="react-chat-window-shell"></div></div></body>',
    { url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  const dispatched = [];
  const hostlessStandaloneSnap = makeSnapshot({
    hostKind: undefined,
    minimizedImplementation: 'external-ball-opacity-carrier',
    bounds: { x: 100, y: 120, width: 420, height: 220 },
  });
  delete hostlessStandaloneSnap.hostKind;

  w.nekoChatWindow = { getBounds: async () => ({ x: 100, y: 120, width: 420, height: 220 }) };
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true, supportsWorkAreaClamp: true },
      getLatestSnapshot: () => hostlessStandaloneSnap,
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true, snapshot: hostlessStandaloneSnap };
      },
    },
  };

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/standalone-window-adapter.js');
  w.nekoChatSurfaceProtocol.connect();
  w.nekoStandaloneWindowAdapter.init();
  await flush();

  assert.equal(w.nekoChatSurfaceProtocol.getHostKind(), null);
  assert.equal(w.nekoStandaloneWindowAdapter.isStandaloneElectronWindow(), true, 'snapshot omitting hostKind must fall back to !isSameWindowHostedView()');

  w.document.body.classList.add('composer-has-attachments');
  w.dispatchEvent(new w.Event('react-chat-window:composer-attachments-change'));
  await flush();

  const boundsCmds = dispatched.filter((c) => c.kind === 'request-bounds');
  assert.equal(boundsCmds.length, 1, 'standalone window must still dispatch request-bounds when snapshot omits hostKind');
  assert.equal(boundsCmds[0].bounds.height, 385);
});

test('GameRouteSync reconciles when `/` pageConfigReady populates lanlan_name after 15s with zero DOM ready events', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  const clock = installManualClock(w);
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: '', gameRouteStateRevision: 0 };
  w.lanlan_config = { lanlan_name: '' };

  let resolvePageConfigReady = null;
  w.pageConfigReady = new Promise((resolve) => { resolvePageConfigReady = resolve; });

  const fetched = [];
  w.fetch = async (url) => {
    fetched.push(url);
    return {
      ok: true,
      json: async () => ({ active: true, game_type: 'soccer', sdk_route_instance_id: 'r-late-pc', session_id: 's-late-pc' }),
    };
  };

  const dispatched = [];
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true };
      },
    },
  };

  w.eval(foundationScript('game-route-sync'));
  assert.equal(fetched.length, 0);

  // Advance past the 15s timer ceiling with lanlan_name still empty -> zero timers remain.
  await clock.advance(16000);
  assert.equal(clock.timers.size, 0, 'zero timers after 15s deadline');
  assert.equal(fetched.length, 0);

  // Later `/` loadPageConfig() writes lanlan_config.lanlan_name and resolves pageConfigReady
  // WITHOUT dispatching neko:config-injected / appStateReady / voice-input-socket-open.
  w.lanlan_config.lanlan_name = 'xiao8';
  resolvePageConfigReady(true);
  await flush();

  assert.equal(fetched.length, 1, 'pageConfigReady resolution past 15s must trigger one-shot startup reconciliation');
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].kind, 'reconcile-game-state');
  assert.equal(dispatched[0].active, true);
  assert.equal(dispatched[0].roundKey, 'r-late-pc');
});

test('index.html avatar-visibility listener replays cached active route when GameRouteSync bootstrap resolves before the inline script runs', async (t) => {
  const indexDom = new JSDOM(INDEX_HTML);
  const avatarScript = [...indexDom.window.document.querySelectorAll('script:not([src])')]
    .map((el) => el.textContent || '')
    .find((src) => src.includes('function applyGameWindowState'));
  indexDom.window.close();
  assert.ok(avatarScript, 'templates/index.html must contain the avatar game-window visibility inline script');

  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'xiao8', gameRouteStateRevision: 0 };
  w.fetch = async () => ({
    ok: true,
    json: async () => ({ active: true, game_type: 'soccer', sdk_route_instance_id: 'r-early-avatar', session_id: 's-early-avatar' }),
  });

  let pausedCount = 0;
  let resumedCount = 0;
  w.live2dManager = {
    pauseRendering: () => { pausedCount += 1; },
    resumeRendering: () => { resumedCount += 1; },
  };

  // 1. GameRouteSync loads at index.html:521 and its bootstrap fetch resolves BEFORE index.html:660 runs.
  w.eval(foundationScript('game-route-sync'));
  await flush();
  assert.equal(w.document.body.classList.contains('neko-game-active'), false);
  assert.equal(pausedCount, 0);

  // 2. Later inline script at index.html:660 registers its listener and immediately replays cached route.
  w.eval(avatarScript);
  assert.equal(w.document.body.classList.contains('neko-game-active'), true, 'late avatar listener must hide avatar via cached GameRouteSync active route');
  assert.equal(pausedCount, 1, 'late avatar listener must pause avatar rendering immediately on replay');

  // 3. Subsequent game close resumes rendering and clears .neko-game-active.
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', { detail: { action: 'closed' } }));
  assert.equal(w.document.body.classList.contains('neko-game-active'), false);
  assert.equal(resumedCount, 1);
});

test('GameRouteSync defers local opened dispatch until DOMContentLoaded while document is loading, while Pet uploads reconcile-game-state immediately', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  let readyStateValue = 'loading';
  Object.defineProperty(w.document, 'readyState', {
    configurable: true,
    get: () => readyStateValue,
  });
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'xiao8', gameRouteStateRevision: 0 };
  w.fetch = async () => ({
    ok: true,
    json: async () => ({ active: true, game_type: 'soccer', sdk_route_instance_id: 'r-dom-defer', session_id: 's-dom-defer' }),
  });

  const dispatched = [];
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true };
      },
    },
  };

  // 1. GameRouteSync loads while document.readyState === 'loading' and fetch resolves before later scripts attach.
  w.eval(foundationScript('game-route-sync'));
  await flush();

  // Pet upstream reconcile-game-state MUST fire immediately without waiting for DOMContentLoaded.
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].kind, 'reconcile-game-state');
  assert.equal(dispatched[0].active, true);
  assert.equal(dispatched[0].roundKey, 'r-dom-defer');

  // 2. Later scripts (e.g. app-game-voice-control.js, app-context-prompt.js) register after fetch resolved.
  // While the bootstrap event is still queued for DOMContentLoaded, getActiveRouteDetail() returns null
  // so inline replay hooks do not double-process the same opened event before DOMContentLoaded fires.
  assert.equal(w.nekoGameRouteSync.getActiveRouteDetail(), null, 'getActiveRouteDetail must return null while DOMContentLoaded event is still queued');
  const lateEvents = [];
  w.addEventListener('neko-game-window-state-change', (ev) => lateEvents.push(ev.detail));
  assert.equal(lateEvents.length, 0);

  // 3. Parsing finishes and DOMContentLoaded fires -> all late consumers receive the bootstrap opened event once.
  readyStateValue = 'interactive';
  w.document.dispatchEvent(new w.Event('DOMContentLoaded'));
  assert.equal(lateEvents.length, 1, 'late listeners must receive deferred bootstrap opened event on DOMContentLoaded');
  assert.equal(lateEvents[0].action, 'opened');
  assert.equal(lateEvents[0].routeInstanceId, 'r-dom-defer');
  assert.equal(lateEvents[0].__fromGameRouteSyncBootstrap, true);
  assert.equal(w.nekoGameRouteSync.getActiveRouteDetail().routeInstanceId, 'r-dom-defer', 'getActiveRouteDetail becomes available once DOMContentLoaded flushes');
  assert.equal(dispatched.length, 1, 'deferred local dispatch must not duplicate Pet upstream reconcile-game-state');
});

test('GameRouteSync clears cached route when character switches before queued DOMContentLoaded event flushes', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  let readyStateValue = 'loading';
  Object.defineProperty(w.document, 'readyState', {
    configurable: true,
    get: () => readyStateValue,
  });
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'charA', gameRouteStateRevision: 0 };
  w.fetch = async () => ({
    ok: true,
    // Even if server returns a different display name, request lan ('charA') governs character identity.
    json: async () => ({ active: true, lanlan_name: 'charA-alias', game_type: 'soccer', sdk_route_instance_id: 'r-stale-dom', session_id: 's-stale-dom' }),
  });

  const lateEvents = [];
  w.addEventListener('neko-game-window-state-change', (ev) => lateEvents.push(ev.detail));
  w.eval(foundationScript('game-route-sync'));
  await flush();

  // Character switches to charB before DOMContentLoaded fires.
  w.appState.lanlan_name = 'charB';
  readyStateValue = 'interactive';
  w.document.dispatchEvent(new w.Event('DOMContentLoaded'));
  assert.equal(lateEvents.length, 0, 'queued DOMContentLoaded event for charA must be dropped after switch to charB');
  assert.equal(w.nekoGameRouteSync.getActiveRouteDetail(), null, 'dropped queued route must also clear lastActiveRouteDetail');
});

test('surfaceProtocol ignores delayed in-flight command reply snapshots and capability acks after destroy() without resubscribing to machine', async (t) => {
  const dom = new JSDOM(
    '<!doctype html><body class="electron-chat-window neko-electron-runtime"><div id="react-chat-window-overlay" hidden></div></body>',
    { url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only' }
  );
  t.after(() => dom.window.close());

  const w = dom.window;
  const seq1 = makeSnapshot({ seq: 1, hostKind: 'standalone', surfaceMode: 'compact', effectiveSurfaceMode: 'compact' });
  const seq2 = makeSnapshot({ seq: 2, hostKind: 'pet', surfaceMode: 'minimized', effectiveSurfaceMode: 'minimized' });
  let resolveCapReply = null;

  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true, supportsWorkAreaClamp: true },
      getLatestSnapshot: () => seq1,
      dispatchCommand: (cmd) => {
        if (cmd.kind === 'client-capabilities') {
          return new Promise((resolve) => { resolveCapReply = resolve; });
        }
        return Promise.resolve({ accepted: true, snapshot: seq1 });
      },
    },
  };

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');

  const proto = w.nekoChatSurfaceProtocol;
  const machine = chatHostContext(dom.getInternalVMContext()).shellStateMachine;
  const connectPromise = proto.connect();
  assert.ok(resolveCapReply, 'client-capabilities request should be in flight');

  // Destroy protocol BEFORE client-capabilities reply arrives.
  proto.destroy();
  assert.equal(proto.getStatus().connected, false);
  assert.equal(proto.getStatus().lastSeenSeq, 1);

  // Delayed reply arrives with seq=2 and accepted=true -> caller still gets reply,
  // but destroyed protocol must NOT ingest seq=2, mark capabilitiesReported, or resubscribe to machine!
  resolveCapReply({ accepted: true, snapshot: seq2 });
  const results = await connectPromise;
  assert.equal(results[0].accepted, true, 'caller must still receive the resolved reply');
  assert.equal(proto.getStatus().connected, false);
  assert.equal(proto.getStatus().capabilitiesReported, false, 'delayed pre-destroy ack must not set capabilitiesReported');
  assert.equal(proto.getStatus().lastSeenSeq, 1, 'delayed pre-destroy reply must not ingest seq=2');

  // Subsequent machine seq=3 must NOT propagate to the destroyed protocol instance.
  machine.applyAuthoritativeSnapshot(makeSnapshot({ seq: 3, hostKind: 'screen', surfaceMode: 'compact', effectiveSurfaceMode: 'compact' }));
  assert.equal(proto.getStatus().lastSeenSeq, 1, 'destroyed protocol must remain unsubscribed from machine');

  // Direct ingestSnapshot(), subscribe(), and getLatestSnapshot() after destroy() (even when cache was empty)
  // must NOT resubscribe to machine or ingest snapshots until connect() restores the instance.
  const directRes = proto.ingestSnapshot(makeSnapshot({ seq: 4, hostKind: 'pet', surfaceMode: 'compact', effectiveSurfaceMode: 'compact' }));
  assert.equal(directRes.applied, false);
  assert.equal(directRes.reason, 'destroyed');
  const postDestroyNotified = [];
  proto.subscribe((snap) => postDestroyNotified.push(snap.seq));
  machine.applyAuthoritativeSnapshot(makeSnapshot({ seq: 5, hostKind: 'pet', surfaceMode: 'compact', effectiveSurfaceMode: 'compact' }));
  assert.deepEqual(postDestroyNotified, [], 'subscribe() after destroy() must remain a no-op until connect()');
  assert.equal(proto.getStatus().lastSeenSeq, 1);

  // Also test empty-cache destroy -> preload later supplies snapshot -> getLatestSnapshot() must NOT ingest/resubscribe.
  let preloadSnap = null;
  const freshProto = chatHostContext(dom.getInternalVMContext()).createChatSurfaceProtocol({
    window: w,
    getDesktopChatSurface: () => ({
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      getLatestSnapshot: () => preloadSnap,
      dispatchCommand: async () => ({ accepted: true }),
    }),
  });
  freshProto.destroy();
  preloadSnap = makeSnapshot({ seq: 6, hostKind: 'pet', surfaceMode: 'compact', effectiveSurfaceMode: 'compact' });
  assert.equal(freshProto.getLatestSnapshot(), null, 'getLatestSnapshot() on destroyed empty-cache instance must not hydrate or resubscribe');
  assert.equal(freshProto.getStatus().lastSeenSeq, -1);

  // Reconnecting restores normal snapshot ingestion and subscription.
  await freshProto.connect();
  assert.equal(freshProto.getStatus().connected, true);
  assert.equal(freshProto.getStatus().lastSeenSeq, 6);
});

test('GameRouteSync discards stale startup fetch on mid-fetch character switch (re-reconciling new character) and keeps shared gameRouteStateRevision read-only so concurrent WS reconnect completes appState repair', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'charA', gameRouteStateRevision: 0, proactiveChatEnabled: true, gameRouteActive: false };

  let resolveFetchA = null;
  let resolveFetchB = null;
  w.fetch = (url) => new Promise((resolve) => {
    if (String(url).includes('charA')) resolveFetchA = resolve;
    else if (String(url).includes('charB')) resolveFetchB = resolve;
  });

  const dispatched = [];
  const localEvents = [];
  w.addEventListener('neko-game-window-state-change', (ev) => localEvents.push(ev.detail));
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true };
      },
    },
  };

  w.eval(foundationScript('game-route-sync'));
  assert.ok(resolveFetchA, 'startup fetch for charA should be in flight');

  // User switches to charB BEFORE charA response returns -> late charA response is dropped
  // AND GameRouteSync automatically triggers reconciliation for charB.
  w.appState.lanlan_name = 'charB';
  resolveFetchA({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'charA', game_type: 'soccer', sdk_route_instance_id: 'r-charA', session_id: 's-charA' }),
  });
  await flush();
  assert.equal(dispatched.length, 0, 'late response for previous character must be dropped');
  assert.equal(localEvents.length, 0, 'late response for previous character must not dispatch opened');
  assert.equal(w.nekoGameRouteSync.getActiveRouteDetail(), null);
  assert.ok(resolveFetchB, 'discarding stale charA fetch must automatically kick off reconcileNow for current charB');

  // Simulate concurrent WS onopen syncGameWindowStateOnWsConnect capturing routeRevisionAtRequest before startup resolves.
  const wsRouteRevisionAtRequest = w.appState.gameRouteStateRevision;
  let proactiveStopped = false;
  resolveFetchB({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'charB', game_type: 'soccer', sdk_route_instance_id: 'r-charB', session_id: 's-charB' }),
  });
  await flush();
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].roundKey, 'r-charB');
  // Shared gameRouteStateRevision MUST stay unchanged so concurrent WS reconnect still passes its check and repairs appState.
  assert.equal(w.appState.gameRouteStateRevision, wsRouteRevisionAtRequest, 'GameRouteSync must not mutate shared appState.gameRouteStateRevision');
  if (w.appState.gameRouteStateRevision === wsRouteRevisionAtRequest) {
    w.appState.gameRouteActive = true;
    proactiveStopped = true;
  }
  assert.equal(w.appState.gameRouteActive, true);
  assert.equal(proactiveStopped, true);
});

test('GameRouteSync dispatches local closed event when reconcileNow confirms active -> inactive transition while sending one upstream clear', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'xiao8', gameRouteStateRevision: 0 };

  let fetchStep = 0;
  w.fetch = async () => {
    fetchStep += 1;
    // Step 1 (init): inactive -> must NOT emit spurious local closed, must still send upstream active:false.
    // Step 2 (reconcile after missed close): inactive -> MUST emit local closed with bootstrap flag + one upstream active:false.
    return { ok: true, json: async () => ({ active: false }) };
  };

  const dispatched = [];
  const localEvents = [];
  w.addEventListener('neko-game-window-state-change', (ev) => localEvents.push(ev.detail));
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true };
      },
    },
  };

  w.eval(foundationScript('game-route-sync'));
  await flush();
  assert.equal(fetchStep, 1);
  assert.equal(localEvents.length, 0, 'initially inactive startup must not emit spurious local closed');
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].active, false);

  // Live game opens (avatar hides), then live close event is missed.
  w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', {
    detail: { action: 'opened', gameType: 'soccer', routeInstanceId: 'r-miss', sessionId: 's-miss' },
  }));
  await flush();
  assert.equal(dispatched.length, 2);
  assert.equal(dispatched[1].active, true);
  localEvents.length = 0;

  // Explicit reconcileNow returns active: false -> notifies local listeners once AND sends single upstream active: false.
  await w.nekoGameRouteSync.reconcileNow('reconnect');
  assert.equal(localEvents.length, 1, 'reconcile confirming active -> inactive must notify local listeners with closed');
  assert.equal(localEvents[0].action, 'closed');
  assert.equal(localEvents[0].__fromGameRouteSyncBootstrap, true);
  assert.equal(dispatched.length, 3, 'Pet must send exactly one upstream reconcile-game-state({ active: false })');
  assert.equal(dispatched[2].active, false);
});

function extractBracedFunctionFromSource(source, signature) {
  const start = source.indexOf(signature);
  assert.ok(start >= 0, `expected ${signature} in app-websocket.js`);
  const braceOpen = source.indexOf('{', start);
  let depth = 0;
  for (let i = braceOpen; i < source.length; i += 1) {
    const ch = source[i];
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error(`unbalanced braces for ${signature}`);
}

function mountRealWsGameRouteReconcileHelpers(w) {
  const wsSource = readWebSocketSource();
  const snippets = [
    'var S = window.appState;',
    'var _gameRouteReconciliationGeneration = 0;',
    'var GAME_ROUTE_ENDED_IDENTITY_TTL_MS = 120000;',
    'var GAME_ROUTE_ENDED_IDENTITY_LIMIT = 16;',
    extractBracedFunctionFromSource(wsSource, 'function gameRouteStateRevision() {'),
    extractBracedFunctionFromSource(wsSource, 'function advanceGameRouteStateRevision() {'),
    extractBracedFunctionFromSource(wsSource, 'function readSharedGameRouteQueryGeneration() {'),
    extractBracedFunctionFromSource(wsSource, 'function advanceSharedGameRouteQueryGeneration() {'),
    extractBracedFunctionFromSource(wsSource, 'function readAppliedGameRouteQueryGeneration() {'),
    extractBracedFunctionFromSource(wsSource, 'function markAppliedGameRouteQueryGeneration(gen) {'),
    extractBracedFunctionFromSource(wsSource, 'function readCurrentGameRouteCharacterName() {'),
    extractBracedFunctionFromSource(wsSource, 'function pruneRecentlyEndedGameRouteIdentities() {'),
    extractBracedFunctionFromSource(wsSource, 'function rememberEndedGameRouteIdentity(gameType, sessionId, routeInstanceId) {'),
    extractBracedFunctionFromSource(wsSource, 'function repairGameRouteAppStateFromSnapshot(data, lan, options) {'),
    'window.nekoRepairGameRouteAppStateFromSnapshot = repairGameRouteAppStateFromSnapshot;',
    extractBracedFunctionFromSource(wsSource, 'function syncGameWindowStateOnWsConnect() {'),
    'window.__testSyncGameWindowStateOnWsConnect = syncGameWindowStateOnWsConnect;',
  ].join('\n');
  w.eval(`(function () {\n${snippets}\n})();`);
}

test('Shared gameRouteQueryGeneration orders concurrent WS reconnect and GameRouteSync reads in BOTH directions while preserving appState repair and ended_route tombstone', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = {
    lanlan_name: 'xiao8',
    gameRouteStateRevision: 0,
    gameRouteActive: true,
    gameRouteGameType: 'drawing-guess',
    gameRouteCharacterName: 'xiao8',
    gameRouteSessionId: 's-ended',
    gameRouteInstanceId: 'r-ended',
    gameRouteRecentlyEndedIdentities: [],
    proactiveChatEnabled: true,
    proactiveChatWasStoppedByGameRoute: true,
  };

  let stopProactiveCount = 0;
  let scheduleProactiveCount = 0;
  w.stopProactiveChatSchedule = () => { stopProactiveCount += 1; };
  w.scheduleProactiveChat = () => { scheduleProactiveCount += 1; };

  const pendingFetches = [];
  w.fetch = () => new Promise((resolve) => pendingFetches.push(resolve));

  const dispatched = [];
  const localEvents = [];
  let sessionIdObservedDuringClose = null;
  w.addEventListener('neko-game-window-state-change', (ev) => {
    localEvents.push(ev.detail);
    if (ev.detail && ev.detail.action === 'closed') {
      sessionIdObservedDuringClose = w.appState.gameRouteSessionId;
    }
  });
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true };
      },
    },
  };

  mountRealWsGameRouteReconcileHelpers(w);
  // 1) Direction A (Greptile P1): WS reconnect starts FIRST (seq=1), then GameRouteSync startup starts SECOND (seq=2).
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(pendingFetches.length, 1);
  w.eval(foundationScript('game-route-sync'));
  assert.equal(pendingFetches.length, 2, 'startup fetch should start after WS reconnect fetch');

  // Newer startup fetch (seq=2) resolves FIRST with active: false + ended_route.
  pendingFetches[1]({
    ok: true,
    json: async () => ({
      active: false,
      ended_route: { game_type: 'drawing-guess', session_id: 's-ended', sdk_route_instance_id: 'r-ended' },
    }),
  });
  await flush();
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].active, false);
  assert.equal(sessionIdObservedDuringClose, 's-ended', 'appState repair must run AFTER closed dispatch');
  assert.equal(w.appState.gameRouteActive, false, 'winning GameRouteSync must repair appState.gameRouteActive');
  assert.equal(scheduleProactiveCount, 1, 'winning GameRouteSync must restore proactive chat');
  assert.equal(w.appState.gameRouteRecentlyEndedIdentities.length, 1, 'winning GameRouteSync must record ended_route tombstone');
  assert.equal(w.appState.gameRouteRecentlyEndedIdentities[0].sessionId, 's-ended');

  // Older WS reconnect fetch (seq=1) arrives LATE with stale active: true -> MUST BE DROPPED.
  pendingFetches[0]({
    ok: true,
    json: async () => ({
      active: true,
      lanlan_name: 'xiao8',
      game_type: 'drawing-guess',
      session_id: 's-ended',
      sdk_route_instance_id: 'r-ended',
    }),
  });
  await flush();
  assert.equal(dispatched.length, 1, 'older WS reconnect reply must NOT overwrite newer startup active:false on desktop host');
  assert.equal(w.appState.gameRouteActive, false, 'older WS reconnect reply must NOT re-enable stale gameRouteActive');
  assert.equal(stopProactiveCount, 0);

  // 2) Direction A reverse polarity: WS reconnect starts FIRST (stale active: false), GameRouteSync starts SECOND (newer active: true).
  w.__testSyncGameWindowStateOnWsConnect();
  const newerOpenPromise = w.nekoGameRouteSync.reconcileNow('manual-open');
  assert.equal(pendingFetches.length, 4);

  pendingFetches[3]({
    ok: true,
    json: async () => ({
      active: true,
      lanlan_name: 'xiao8',
      game_type: 'drawing-guess',
      session_id: 's-new',
      sdk_route_instance_id: 'r-new',
    }),
  });
  await newerOpenPromise;
  await flush();
  assert.equal(dispatched.length, 2);
  assert.equal(dispatched[1].active, true);
  assert.equal(dispatched[1].roundKey, 'r-new');
  assert.equal(w.appState.gameRouteActive, true);
  assert.equal(stopProactiveCount, 1);

  // Older WS reconnect reply arrives LATE with stale active: false -> MUST BE DROPPED even though revision did not change on opened.
  pendingFetches[2]({
    ok: true,
    json: async () => ({ active: false }),
  });
  await flush();
  assert.equal(dispatched.length, 2, 'older WS reconnect active:false must NOT undo newer active:true on desktop host');
  assert.equal(w.appState.gameRouteActive, true, 'older WS reconnect active:false must NOT clear newer gameRouteActive');
  assert.equal(scheduleProactiveCount, 1);

  // 3) Direction B (cloud-pr-review R5): GameRouteSync starts FIRST (seq=5), WS reconnect starts SECOND (seq=6).
  // Older GameRouteSync resolves FIRST with active: false (while newer WS reconnect is still in flight):
  // GameRouteSync applies immediately WITHOUT advancing gameRouteStateRevision (so newer WS reconnect is NEVER blocked or invalidated),
  // and then newer WS reconnect resolves SECOND and cleanly overwrites with the latest server state!
  const earlierSyncPromise = w.nekoGameRouteSync.reconcileNow('earlier-first');
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(pendingFetches.length, 6);

  const revBeforeEarlier = w.appState.gameRouteStateRevision;
  pendingFetches[4]({
    ok: true,
    json: async () => ({ active: false }),
  });
  await earlierSyncPromise;
  await flush();
  assert.equal(w.appState.gameRouteStateRevision, revBeforeEarlier, 'earlier active:false while newer query is in flight must NOT advance gameRouteStateRevision');
  assert.equal(dispatched.length, 3);
  assert.equal(dispatched[2].active, false);

  pendingFetches[5]({
    ok: true,
    json: async () => ({
      active: true,
      lanlan_name: 'xiao8',
      game_type: 'soccer',
      session_id: 's-newer-ws',
      sdk_route_instance_id: 'r-newer-ws',
    }),
  });
  await flush();
  assert.equal(dispatched.length, 4, 'newer WS reconnect must succeed and overwrite earlier result on desktop host');
  assert.equal(dispatched[3].active, true);
  assert.equal(dispatched[3].roundKey, 'r-newer-ws');
  assert.equal(w.appState.gameRouteActive, true);
  assert.equal(stopProactiveCount, 2, 'newer WS reconnect must complete proactive chat pause');

  // 4) Symmetric reverse: WS reconnect (seq=7) starts FIRST, GameRouteSync (seq=8) starts SECOND.
  // WS reconnect (seq=7) resolves FIRST while GameRouteSync (seq=8) is still in flight ->
  // WS reconnect applies immediately WITHOUT cancelling newer GameRouteSync (seq=8) or advancing revision,
  // and GameRouteSync (seq=8) still wins when it arrives!
  w.__testSyncGameWindowStateOnWsConnect();
  const newerSyncAfterWs = w.nekoGameRouteSync.reconcileNow('newer-after-ws');
  assert.equal(pendingFetches.length, 8);

  pendingFetches[6]({
    ok: true,
    json: async () => ({ active: false }),
  });
  await flush();
  assert.equal(dispatched.length, 5);
  assert.equal(dispatched[4].active, false);

  pendingFetches[7]({
    ok: true,
    json: async () => ({
      active: true,
      lanlan_name: 'xiao8',
      game_type: 'drawing-guess',
      session_id: 's-after-ws',
      sdk_route_instance_id: 'r-after-ws',
    }),
  });
  await newerSyncAfterWs;
  await flush();
  assert.equal(dispatched.length, 6, 'newer GameRouteSync must NOT be cancelled by an older WS reconnect reply arriving first');
  assert.equal(dispatched[5].active, true);
  assert.equal(dispatched[5].roundKey, 'r-after-ws');
  assert.equal(w.appState.gameRouteActive, true);
});

test('GameRouteSync keeps queued DOMContentLoaded bootstrap replay when a newer WS reconnect query fails, and drops it only when a newer result actually applies', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  let fakeReadyState = 'loading';
  Object.defineProperty(w.document, 'readyState', {
    configurable: true,
    get: () => fakeReadyState,
  });
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = { lanlan_name: 'xiao8', gameRouteStateRevision: 0, gameRouteActive: false };

  let repairCalls = 0;
  w.nekoRepairGameRouteAppStateFromSnapshot = (data) => {
    repairCalls += 1;
    w.appState.gameRouteActive = !!(data && data.active);
  };
  const localEvents = [];
  w.addEventListener('neko-game-window-state-change', (ev) => localEvents.push(ev.detail));

  const pendingFetches = [];
  w.fetch = () => new Promise((resolve) => pendingFetches.push(resolve));
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async () => ({ accepted: true }),
    },
  };

  mountRealWsGameRouteReconcileHelpers(w);
  w.nekoRepairGameRouteAppStateFromSnapshot = (data) => {
    repairCalls += 1;
    w.appState.gameRouteActive = !!(data && data.active);
  };

  w.eval(foundationScript('game-route-sync'));
  // 1) Startup succeeds during loading -> host updated, local dispatch + repair queued for DOMContentLoaded.
  pendingFetches[0]({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'xiao8', game_type: 'soccer', session_id: 's-q', sdk_route_instance_id: 'r-q' }),
  });
  await flush();
  assert.equal(localEvents.length, 0, 'loading-phase local dispatch should wait for DOMContentLoaded');
  assert.equal(repairCalls, 0);

  // 2) Newer WS reconnect query starts BEFORE DOMContentLoaded and FAILS with HTTP 503.
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(pendingFetches.length, 2);
  pendingFetches[1]({ ok: false, status: 503 });
  await flush();

  // 3) DOMContentLoaded fires -> queued valid startup replay MUST STILL flush so Pet UI matches desktop host.
  fakeReadyState = 'interactive';
  w.document.dispatchEvent(new w.Event('DOMContentLoaded'));
  await flush();

  assert.equal(localEvents.length, 1, 'failed newer WS query must NOT discard valid queued DOMContentLoaded bootstrap replay');
  assert.equal(localEvents[0].action, 'opened');
  assert.equal(repairCalls, 1, 'appState repair must run when queued bootstrap flushes after failed newer query');
  assert.equal(w.appState.gameRouteActive, true);

  // 4) Queued `closed` during loading while a newer WS reconnect is STILL IN FLIGHT at DOMContentLoaded
  // (CodeRabbit Arch #1): `closed` flushes immediately WITHOUT advancing gameRouteStateRevision, so Pet UI
  // stays synced even if the in-flight WS reconnect later fails, AND a succeeding WS reconnect still applies!
  fakeReadyState = 'loading';
  w.appState.gameRouteActive = true;
  const closePromise = w.nekoGameRouteSync.reconcileNow('loading-close');
  pendingFetches[2]({
    ok: true,
    json: async () => ({ active: false }),
  });
  await closePromise;
  await flush();
  assert.equal(localEvents.length, 1, 'loading-phase closed should wait for DOMContentLoaded');

  // Newer WS reconnect starts and stays in flight across DOMContentLoaded, then fails with 503.
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(pendingFetches.length, 4);
  const revBeforeFlush = w.appState.gameRouteStateRevision;
  fakeReadyState = 'interactive';
  w.document.dispatchEvent(new w.Event('DOMContentLoaded'));
  await flush();

  assert.equal(localEvents.length, 2, 'queued closed must flush on DOMContentLoaded even while a newer query is still in flight');
  assert.equal(localEvents[1].action, 'closed');
  assert.equal(repairCalls, 2);
  assert.equal(w.appState.gameRouteActive, false);
  assert.equal(w.appState.gameRouteStateRevision, revBeforeFlush, 'flushed closed must not advance revision while newer query is in flight');
  pendingFetches[3]({ ok: false, status: 503 });
  await flush();
  assert.equal(w.appState.gameRouteActive, false);

  // 5) Conversely, when a newer WS query ACTUALLY APPLIES before DOMContentLoaded, queued bootstrap IS dropped.
  fakeReadyState = 'loading';
  const nextPromise = w.nekoGameRouteSync.reconcileNow('re-check');
  pendingFetches[4]({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'xiao8', game_type: 'soccer', session_id: 's-q2', sdk_route_instance_id: 'r-q2' }),
  });
  await nextPromise;
  await flush();
  // Simulate a newer query having applied (advancing gameRouteAppliedQueryGeneration).
  w.appState.gameRouteQueryGeneration = (Number(w.appState.gameRouteQueryGeneration) || 0) + 1;
  w.appState.gameRouteAppliedQueryGeneration = w.appState.gameRouteQueryGeneration;
  fakeReadyState = 'interactive';
  w.document.dispatchEvent(new w.Event('DOMContentLoaded'));
  await flush();

  assert.equal(localEvents.length, 2, 'queued bootstrap superseded by an applied newer query must NOT flush');
  assert.equal(repairCalls, 2);
  assert.equal(w.nekoGameRouteSync.getActiveRouteDetail(), null);
});

test('Symmetric applied-watermark never blocks or drops valid replies when a newer WS or GameRouteSync query hangs/fails, and WS reconnect drops late previous-character replies', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = {
    lanlan_name: 'charA',
    gameRouteStateRevision: 0,
    gameRouteActive: false,
    proactiveChatEnabled: true,
  };
  let stopProactiveCount = 0;
  w.stopProactiveChatSchedule = () => { stopProactiveCount += 1; };

  const pendingFetches = [];
  w.fetch = () => new Promise((resolve, reject) => pendingFetches.push({ resolve, reject }));

  const dispatched = [];
  const localEvents = [];
  w.addEventListener('neko-game-window-state-change', (ev) => localEvents.push(ev.detail));
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async (cmd) => {
        dispatched.push(cmd);
        return { accepted: true };
      },
    },
  };

  mountRealWsGameRouteReconcileHelpers(w);
  w.eval(foundationScript('game-route-sync'));
  assert.equal(pendingFetches.length, 1, 'startup fetch seq=1');

  // 1) Startup (seq=1) starts, WS reconnect (seq=2) starts and HANGS / later fails 503 (CodeRabbit #4945762929 & #4945424545):
  // Startup (seq=1) MUST apply IMMEDIATELY without waiting on hanging seq=2!
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(pendingFetches.length, 2, 'WS reconnect fetch seq=2');

  pendingFetches[0].resolve({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'charA', game_type: 'soccer', session_id: 's-recover-1', sdk_route_instance_id: 'r-recover-1' }),
  });
  await flush();
  assert.equal(dispatched.length, 1, 'valid startup result must apply immediately without blocking on a hanging newer WS reconnect');
  assert.equal(dispatched[0].active, true);
  assert.equal(dispatched[0].roundKey, 'r-recover-1');
  assert.equal(localEvents.length, 1);
  assert.equal(w.appState.gameRouteActive, true);
  assert.equal(stopProactiveCount, 1);

  // Even when a 3rd reconcileNow() (seq=3) fails AND hanging seq=2 fails 503 (CodeRabbit #4945762938), seq=1 stays cleanly applied.
  const failedThird = w.nekoGameRouteSync.reconcileNow('third-fails');
  assert.equal(pendingFetches.length, 3);
  pendingFetches[2].resolve({ ok: false, status: 503 });
  pendingFetches[1].resolve({ ok: false, status: 503 });
  await failedThird;
  await flush();
  assert.equal(dispatched.length, 1, 'HTTP 503 must NEVER synthesize active:false');
  assert.equal(w.appState.gameRouteActive, true);

  // 2) Symmetric direction (CodeRabbit #4945762918): WS reconnect (seq=4) starts, GameRouteSync (seq=5) starts and FAILS 503,
  // WS reconnect (seq=4) returns valid active:true -> MUST APPLY and repair appState!
  w.appState.gameRouteActive = false;
  w.__testSyncGameWindowStateOnWsConnect();
  const failingSync = w.nekoGameRouteSync.reconcileNow('later-fails');
  assert.equal(pendingFetches.length, 5);

  pendingFetches[4].reject(new Error('network down'));
  await failingSync;
  pendingFetches[3].resolve({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'charA', game_type: 'drawing-guess', session_id: 's-ws-survives', sdk_route_instance_id: 'r-ws-survives' }),
  });
  await flush();
  assert.equal(dispatched.length, 2, 'WS reconnect reply must apply when later GameRouteSync query failed');
  assert.equal(dispatched[1].active, true);
  assert.equal(dispatched[1].roundKey, 'r-ws-survives');
  assert.equal(w.appState.gameRouteActive, true);

  // 3) Previous-character guard in WS reconnect (CodeRabbit #4945424560):
  // WS reconnect starts for charA, character switches to charB during reconnect delay, late charA HTTP 200 arrives -> DROPPED.
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(pendingFetches.length, 6);
  w.appState.lanlan_name = 'charB';
  pendingFetches[5].resolve({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'charA', game_type: 'soccer', session_id: 's-old-charA', sdk_route_instance_id: 'r-old-charA' }),
  });
  await flush();
  assert.equal(dispatched.length, 2, 'late WS reconnect reply for previous character charA must NOT upload to desktop host');
  assert.equal(localEvents.length, 2, 'late WS reconnect reply for previous character charA must NOT dispatch opened');
});

test('surfaceProtocol never reports cached:true with snapshot:null and isolates stale unsubscribe handles across destroy/connect cycles', async (t) => {
  const dom = new JSDOM('<!doctype html><html><body></body></html>', {
    url: 'http://127.0.0.1:48911/chat',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  let getSnapshotCount = 0;
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      getLatestSnapshot: () => null,
      dispatchCommand: async (cmd) => {
        if (cmd.kind === 'get-snapshot') {
          getSnapshotCount += 1;
          return {
            accepted: true,
            snapshot: {
              protocolVersion: 1,
              seq: 4,
              hostKind: 'standalone',
              minimizedImplementation: 'external-ball-opacity-carrier',
              presentation: 'expanded',
              compactChatState: 'default',
            },
          };
        }
        return { accepted: true };
      },
    },
  };

  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  // Case A: Mock machine reports lastSnapshotSeq >= 0 without getLastSnapshot() -> MUST NOT return cached:true with snapshot:null.
  const protoWithoutSnap = chatHostContext(dom.getInternalVMContext()).createChatSurfaceProtocol({
    window: w,
    shellStateMachine: { getState: () => ({ lastSnapshotSeq: 1 }) },
  });
  const replyA = await protoWithoutSnap.requestInitialSnapshotIfMissing();
  assert.equal(getSnapshotCount, 1, 'when no actual snapshot is cached, requestInitialSnapshotIfMissing must fall back to get-snapshot');
  assert.ok(replyA.snapshot && replyA.snapshot.seq === 4);

  // Case B: Real bootstrap-02 state machine already applied seq:1 -> getLastSnapshot() hydrates cache without extra get-snapshot.
  loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
  const realMachine = chatHostContext(dom.getInternalVMContext()).createChatShellStateMachine({ eventTarget: w });
  realMachine.applyAuthoritativeSnapshot({
    protocolVersion: 1,
    seq: 1,
    hostKind: 'standalone',
    minimizedImplementation: 'external-ball-opacity-carrier',
    presentation: 'expanded',
    compactChatState: 'default',
  });
  const protoWithRealMachine = chatHostContext(dom.getInternalVMContext()).createChatSurfaceProtocol({
    window: w,
    shellStateMachine: realMachine,
  });
  const countBeforeB = getSnapshotCount;
  const replyB = await protoWithRealMachine.requestInitialSnapshotIfMissing();
  assert.equal(getSnapshotCount, countBeforeB, 'real machine getLastSnapshot() satisfies B3 without redundant get-snapshot');
  assert.equal(replyB.cached, true);
  assert.ok(replyB.snapshot && replyB.snapshot.seq === 1, 'cached:true must always return a non-null snapshot');

  // Case B2 (CodeRabbit #4945762911): machine advances to seq:2 AFTER pre-connect requestInitialSnapshotIfMissing()
  // -> because requestInitialSnapshotIfMissing() subscribed before hydrating, getLatestSnapshot() reflects seq:2!
  realMachine.applyAuthoritativeSnapshot({
    protocolVersion: 1,
    seq: 2,
    hostKind: 'standalone',
    minimizedImplementation: 'external-ball-opacity-carrier',
    presentation: 'expanded',
    compactChatState: 'input',
  });
  assert.equal(protoWithRealMachine.getLatestSnapshot().seq, 2, 'pre-connect hydration must stay synced with subsequent machine snapshots');

  // Case C: Stale unsubscribe handle from before destroy() must NOT remove a new subscription with the same callback after connect().
  const seenSeqs = [];
  const sharedListener = (snap) => seenSeqs.push(snap.seq);
  const unsubOld = protoWithRealMachine.subscribe(sharedListener);
  protoWithRealMachine.destroy();
  await protoWithRealMachine.connect();
  const unsubNew = protoWithRealMachine.subscribe(sharedListener);

  // Calling stale unsubOld MUST NOT remove unsubNew!
  unsubOld();
  protoWithRealMachine.ingestSnapshot({
    protocolVersion: 1,
    seq: 3,
    hostKind: 'standalone',
    minimizedImplementation: 'external-ball-opacity-carrier',
    presentation: 'expanded',
    compactChatState: 'input',
  });
  assert.deepEqual(seenSeqs, [3], 'stale unsubscribe from pre-destroy must not remove re-registered listener');

  // Calling current unsubNew properly unsubscribes.
  unsubNew();
  protoWithRealMachine.ingestSnapshot({
    protocolVersion: 1,
    seq: 4,
    hostKind: 'standalone',
    minimizedImplementation: 'external-ball-opacity-carrier',
    presentation: 'expanded',
    compactChatState: 'default',
  });
  assert.deepEqual(seenSeqs, [3], 'active unsubscribe handle must still remove its own subscription');

  // Case D (CodeRabbit Arch #2): explicit supportsSurfaceSnapshot:false takes precedence over getLatestSnapshot presence.
  const domOptOut = new JSDOM('<!doctype html><html><body></body></html>', {
    url: 'http://127.0.0.1:48911/chat',
    runScripts: 'outside-only',
  });
  t.after(() => domOptOut.window.close());
  const wOpt = domOptOut.window;
  let optOutDispatches = 0;
  wOpt.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: false },
      getLatestSnapshot: () => null,
      dispatchCommand: async () => {
        optOutDispatches += 1;
        return { accepted: false };
      },
    },
  };
  loadChatPart(domOptOut, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
  loadChatPart(domOptOut, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
  assert.equal(chatHostContext(domOptOut.getInternalVMContext()).shellStateMachine.isAuthoritativeSnapshotDriven(), false, 'explicit supportsSurfaceSnapshot:false must disable snapshot delegation even when getLatestSnapshot exists');
  const localLease = chatHostContext(domOptOut.getInternalVMContext()).shellStateMachine.acquireLease({
    owner: 'theater',
    leaseId: 'theater:local-optout',
    desiredPresentation: 'expanded',
    desiredCompactState: 'input',
  });
  assert.equal(localLease.accepted, true, 'theater lease must succeed locally when supportsSurfaceSnapshot is explicitly false');
  assert.equal(localLease.delegatedToHost, undefined);
  assert.equal(optOutDispatches, 0, 'explicit supportsSurfaceSnapshot:false must not delegate lease commands to host');
});

test('app-theater-runtime keeps theater lease on beforeunload, releases on pagehide, and reacquires on BFCache pageshow restore', async (t) => {
  const dom = new JSDOM('<!doctype html><html><body></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  const leaseCalls = [];
  w.appState = { lanlan_name: 'Neko' };
  w.nekoTheaterTransport = {
    MESSAGE_SCHEMA: 'theater-v2',
    createId: (prefix) => `${prefix}bf`,
    createMessage: (sender, body) => Object.assign({ sender, schema: 'theater-v2' }, body),
    requestJson: async (url) => {
      if (String(url).includes('/api/theater-numeric/session/s-bf')) {
        return {
          ok: true,
          story_title: 'BFCache Story',
          participants: { player_name: 'Player', catgirl_name: 'Neko' },
          scene: { terminal: false },
          suggested_inputs: ['hi'],
          session: {
            story_package_id: 'story-bf',
            session_id: 's-bf',
            revision: 1,
            lifecycle_revision: 0,
            status: 'active',
            opening_performance: null,
            performance_history: [],
          },
        };
      }
      return { ok: true };
    },
  };
  w.reactChatWindowHost = {
    getState: () => ({ composerExternallyLocked: false, composerHiddenRequested: false, goodbyeComposerHidden: false }),
    getChatSurfaceMode: () => 'compact',
    setChatSurfaceMode() {},
    setViewProps() {},
    setComposerHidden() {},
    setGoodbyeComposerHidden() {},
    setOnTheaterSubmit() {},
    setOnTheaterSuggestedInputSelect() {},
    setOnTheaterEnd() {},
    openWindow() {},
    acquireLease: (lease) => {
      leaseCalls.push(['acquire', lease]);
      return { accepted: true };
    },
    releaseLease: (owner, opts) => {
      leaseCalls.push(['release', owner, opts]);
    },
  };
  w.sessionStorage.setItem('neko.theater.numeric.v2.capsule-pointer.v1', JSON.stringify({
    story_id: 'story-bf',
    session_id: 's-bf',
    chat_surface_mode: 'compact',
  }));

  w.eval(flatDomainScript('static/app/app-theater-runtime.js'));
  await flush();
  const initialAcquires = leaseCalls.filter(([k]) => k === 'acquire').length;
  assert.ok(initialAcquires >= 1, 'active theater must acquire lease on boot');

  // beforeunload (potentially canceled) must NOT release the theater lease.
  w.dispatchEvent(new w.Event('beforeunload'));
  assert.equal(leaseCalls.filter(([k]) => k === 'release').length, 0, 'beforeunload must not release theater lease');

  // BFCache pagehide (persisted: true) releases lease while away from page.
  const hideEv = new w.Event('pagehide');
  Object.defineProperty(hideEv, 'persisted', { value: true });
  w.dispatchEvent(hideEv);
  assert.equal(leaseCalls.filter(([k]) => k === 'release').length, 1, 'pagehide must release theater lease');

  // BFCache pageshow (persisted: true) restores active theater and reacquires lease.
  const showEv = new w.Event('pageshow');
  Object.defineProperty(showEv, 'persisted', { value: true });
  w.dispatchEvent(showEv);
  assert.equal(
    leaseCalls.filter(([k]) => k === 'acquire').length,
    initialAcquires + 1,
    'pageshow(persisted) must reacquire theater lease while theater remains active'
  );
});

test('bootstrap-01-surface-protocol replays pre-bootstrap buffered snapshot before aligning cache to machine state and notifies pre-load subscribers once', async (t) => {
  // Subcase A: buffered epoch '2' beats machine's direct epoch '1' — connect() must keep protocol cache on '2'.
  {
    const dom = new JSDOM('<!doctype html><body class="electron-chat-window neko-electron-runtime"></body>', {
      url: 'http://127.0.0.1:48911/chat',
      runScripts: 'outside-only',
    });
    t.after(() => dom.window.close());

    const w = dom.window;
    w.nekoDesktopHost = {
      chatSurface: {
        capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
        getLatestSnapshot: () => null,
        dispatchCommand: async () => ({ accepted: true }),
      },
    };
    loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
    const parts = chatHostContext(dom.getInternalVMContext());
    const proto = parts.createChatSurfaceProtocol({ window: w });

    const buffered2 = makeSnapshot({
      hostSession: '2',
      seq: 1,
      surfaceMode: 'full',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    });
    const bufRes = proto.ingestSnapshot(buffered2);
    assert.equal(bufRes.applied, true);

    loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
    const lazyMachine = parts.shellStateMachine;
    const direct1 = makeSnapshot({
      hostSession: '1',
      seq: 50,
      surfaceMode: 'compact',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    });
    assert.equal(lazyMachine.applyAuthoritativeSnapshot(direct1).applied, true);

    await proto.connect();
    assert.equal(lazyMachine.getLastSnapshot().hostSession, '2', 'machine must accept buffered epoch 2');
    assert.equal(lazyMachine.getLastSnapshot().seq, 1);
    assert.equal(proto.getLatestSnapshot().hostSession, '2', 'protocol cache must NOT stay overwritten with stale epoch 1');
    assert.equal(proto.getLatestSnapshot().seq, 1);
    assert.equal(proto.getStatus().lastSeenEpoch, '2');

    // Destroyed instance must still block subsequent snapshot ingestion.
    proto.destroy();
    const afterDestroy = proto.ingestSnapshot(makeSnapshot({
      hostSession: '2',
      seq: 2,
      surfaceMode: 'compact',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    }));
    assert.equal(afterDestroy.applied, false);
    assert.equal(afterDestroy.reason, 'destroyed');
  }

  // Subcase B: buffered epoch '1' is rejected by machine holding epoch '2' — protocol cache must align to machine's '2'.
  {
    const dom = new JSDOM('<!doctype html><body class="electron-chat-window neko-electron-runtime"></body>', {
      url: 'http://127.0.0.1:48911/chat',
      runScripts: 'outside-only',
    });
    t.after(() => dom.window.close());

    const w = dom.window;
    w.nekoDesktopHost = {
      chatSurface: {
        capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
        getLatestSnapshot: () => null,
        dispatchCommand: async () => ({ accepted: true }),
      },
    };
    loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
    const parts = chatHostContext(dom.getInternalVMContext());
    const proto = parts.createChatSurfaceProtocol({ window: w });
    const seen = [];
    proto.subscribe((snap) => seen.push(`${snap.hostSession}:${snap.seq}`));

    proto.ingestSnapshot(makeSnapshot({
      hostSession: '1',
      seq: 50,
      surfaceMode: 'compact',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    }));

    loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
    const lazyMachine = parts.shellStateMachine;
    lazyMachine.applyAuthoritativeSnapshot(makeSnapshot({
      hostSession: '2',
      seq: 1,
      surfaceMode: 'full',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    }));

    await proto.connect();
    assert.equal(lazyMachine.getLastSnapshot().hostSession, '2');
    assert.equal(proto.getLatestSnapshot().hostSession, '2', 'protocol cache must sync to machine-retained epoch 2 when buffered epoch 1 is rejected');
    assert.equal(proto.getLatestSnapshot().seq, 1);
    assert.deepEqual(seen, ['1:50', '2:1']);
  }

  // Subcase C: pre-load subscriber is notified ONCE when first machine sync advances cache, and duplicate versions stay suppressed.
  {
    const dom = new JSDOM('<!doctype html><body class="electron-chat-window neko-electron-runtime"></body>', {
      url: 'http://127.0.0.1:48911/chat',
      runScripts: 'outside-only',
    });
    t.after(() => dom.window.close());

    const w = dom.window;
    w.nekoDesktopHost = {
      chatSurface: {
        capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
        getLatestSnapshot: () => null,
        dispatchCommand: async () => ({ accepted: true }),
      },
    };
    loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
    const parts = chatHostContext(dom.getInternalVMContext());
    const proto = parts.createChatSurfaceProtocol({ window: w });
    const received = [];
    proto.subscribe((snap) => received.push(`${snap.hostSession}:${snap.seq}`));

    loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
    const lazyMachine = parts.shellStateMachine;
    const snap1 = makeSnapshot({
      hostSession: '1',
      seq: 1,
      surfaceMode: 'full',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    });
    assert.equal(lazyMachine.applyAuthoritativeSnapshot(snap1).applied, true);

    const dupIngest = proto.ingestSnapshot(snap1);
    assert.equal(dupIngest.applied, false);
    assert.equal(proto.getLatestSnapshot().seq, 1);
    assert.deepEqual(received, ['1:1'], 'pre-load subscriber must receive seq:1 when first machine sync advances cache');

    // Re-ingesting the same version must NOT emit duplicate notifications.
    proto.ingestSnapshot(snap1);
    assert.deepEqual(received, ['1:1'], 'duplicate snapshot version must remain suppressed');
  }
});

test('game-route-sync gives explicit nekoChatWindow supportsSurfaceSnapshot:false precedence over chatSurface.getLatestSnapshot', async (t) => {
  for (const nekoChatWindow of [
    { capabilities: { supportsSurfaceSnapshot: false } },
    { supportsSurfaceSnapshot: false },
  ]) {
    const dom = new JSDOM('<!doctype html><body class="electron-chat-window neko-electron-runtime"></body>', {
      url: 'http://127.0.0.1:48911/chat',
      runScripts: 'outside-only',
    });
    t.after(() => dom.window.close());

    const w = dom.window;
    w.appState = { lanlan_name: 'xiao8', gameRouteStateRevision: 0 };
    w.nekoChatWindow = nekoChatWindow;
    w.nekoDesktopHost = {
      chatSurface: {
        getLatestSnapshot: () => null,
      },
    };
    const fetchUrls = [];
    w.fetch = async (url) => {
      fetchUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({
          active: true,
          lanlan_name: 'xiao8',
          game_type: 'drawing-guess',
          session_id: 's-opt-out',
          sdk_route_instance_id: 'r-opt-out',
        }),
      };
    };

    w.eval(foundationScript('game-route-sync'));
    await flush();

    assert.equal(w.nekoGameRouteSync.getRole(), 'electron-chat');
    assert.equal(
      w.nekoGameRouteSync.shouldRunBootstrapFetch(),
      true,
      'explicit nekoChatWindow supportsSurfaceSnapshot:false must override chatSurface.getLatestSnapshot'
    );
    assert.equal(fetchUrls.length, 1, 'legacy chat follower with explicit false must run bootstrap route fetch');
    assert.ok(fetchUrls[0].includes('lanlan_name=xiao8'));
    assert.equal(w.nekoGameRouteSync.getActiveRouteDetail().sessionId, 's-opt-out');
  }
});

test('GameRouteSync character-switch fallback is suppressed only by a newer shared query for the new character', async (t) => {
  const dom = new JSDOM('<!doctype html><html class="neko-pet-mode"><body class="neko-pet-mode"></body></html>', {
    url: 'http://127.0.0.1:48911/',
    runScripts: 'outside-only',
  });
  t.after(() => dom.window.close());

  const w = dom.window;
  w.__NEKO_IS_ELECTRON_PET__ = true;
  w.appState = {
    lanlan_name: 'charA',
    gameRouteStateRevision: 0,
    gameRouteActive: false,
    proactiveChatEnabled: false,
  };
  const fetchCalls = [];
  w.fetch = (url) => new Promise((resolve) => {
    fetchCalls.push({ url: String(url), resolve });
  });
  const localEvents = [];
  w.addEventListener('neko-game-window-state-change', (ev) => localEvents.push(ev.detail));
  w.nekoDesktopHost = {
    chatSurface: {
      capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
      dispatchCommand: async () => ({ accepted: true }),
    },
  };

  mountRealWsGameRouteReconcileHelpers(w);
  w.eval(foundationScript('game-route-sync'));
  await flush();
  assert.equal(fetchCalls.length, 1, 'initial Pet startup query for charA');
  assert.ok(fetchCalls[0].url.includes('lanlan_name=charA'));

  // 1) WS connects for charA and advances shared query generation (still for charA!).
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(fetchCalls.length, 2, 'WS connect query for charA');
  assert.ok(fetchCalls[1].url.includes('lanlan_name=charA'));
  assert.equal(w.appState.gameRouteQueryGenerationCharacterName, 'charA');

  // 2) User switches from charA to charB (100ms before charB WS reconnect).
  w.appState.lanlan_name = 'charB';

  // 3) charA startup query resolves during the wait window -> MUST drop charA AND trigger charB fallback!
  fetchCalls[0].resolve({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'charA', game_type: 'soccer', session_id: 's-a', sdk_route_instance_id: 'r-a' }),
  });
  await flush();
  assert.equal(localEvents.length, 0, 'charA startup reply must be dropped after switching to charB');
  assert.equal(fetchCalls.length, 3, 'in-flight charA WS query must NOT suppress charB character-switch fallback');
  assert.ok(fetchCalls[2].url.includes('lanlan_name=charB'));
  assert.equal(w.appState.gameRouteQueryGenerationCharacterName, 'charB');

  // 4) charB's subsequent WS reconnect starts and fails with HTTP 503; charB's fallback still applies charB's route!
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(fetchCalls.length, 4);
  assert.ok(fetchCalls[3].url.includes('lanlan_name=charB'));
  fetchCalls[3].resolve({ ok: false, status: 503 });
  await flush();

  // Late charA WS reply resolves and must be dropped.
  fetchCalls[1].resolve({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'charA', game_type: 'soccer', session_id: 's-a2', sdk_route_instance_id: 'r-a2' }),
  });
  await flush();
  assert.equal(localEvents.length, 0);

  // charB fallback resolves and applies cleanly.
  fetchCalls[2].resolve({
    ok: true,
    json: async () => ({ active: true, lanlan_name: 'charB', game_type: 'drawing-guess', session_id: 's-b', sdk_route_instance_id: 'r-b' }),
  });
  await flush();
  assert.equal(localEvents.length, 1);
  assert.equal(localEvents[0].lanlanName, 'charB');
  assert.equal(w.appState.gameRouteActive, true);
  assert.equal(w.appState.gameRouteCharacterName, 'charB');

  // 5) Conversely, if a newer query for charC has ALREADY started before charB's query resolves, do NOT spawn a duplicate fetch.
  const pCharB = w.nekoGameRouteSync.reconcileNow('check-b');
  assert.equal(fetchCalls.length, 5);
  assert.ok(fetchCalls[4].url.includes('lanlan_name=charB'));
  w.appState.lanlan_name = 'charC';
  w.__testSyncGameWindowStateOnWsConnect();
  assert.equal(fetchCalls.length, 6);
  assert.ok(fetchCalls[5].url.includes('lanlan_name=charC'));
  assert.equal(w.appState.gameRouteQueryGenerationCharacterName, 'charC');

  fetchCalls[4].resolve({
    ok: true,
    json: async () => ({ active: false, lanlan_name: 'charB' }),
  });
  await pCharB;
  await flush();
  assert.equal(fetchCalls.length, 6, 'newer query already started for charC must suppress duplicate character-switch fetch');
});

test('bootstrap-01-surface-protocol aborts outer ingest, subscribe, requestInitialSnapshotIfMissing, and connect when first-sync listener calls destroy()', async (t) => {
  function setupPreLoadScenario(onFirstNotify) {
    const dom = new JSDOM('<!doctype html><body class="electron-chat-window neko-electron-runtime"></body>', {
      url: 'http://127.0.0.1:48911/chat',
      runScripts: 'outside-only',
    });
    t.after(() => dom.window.close());
    const w = dom.window;
    const dispatched = [];
    w.nekoDesktopHost = {
      chatSurface: {
        capabilities: { protocolVersion: 1, supportsSurfaceSnapshot: true },
        getLatestSnapshot: () => null,
        dispatchCommand: async (cmd) => {
          dispatched.push(cmd.kind);
          return { accepted: true };
        },
      },
    };
    loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js');
    const parts = chatHostContext(dom.getInternalVMContext());
    const proto = parts.createChatSurfaceProtocol({ window: w });
    proto.subscribe((snap) => onFirstNotify(proto, snap));

    loadChatPart(dom, 'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js');
    const machine = parts.shellStateMachine;
    const snap1 = makeSnapshot({
      hostSession: '1',
      seq: 1,
      surfaceMode: 'compact',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    });
    assert.equal(machine.applyAuthoritativeSnapshot(snap1).applied, true);
    return { w, proto, machine, dispatched };
  }

  // 1) ingestSnapshot(seq: 2): listener destroys during seq: 1 first sync -> seq: 2 must NOT be applied.
  {
    const { proto, machine } = setupPreLoadScenario((p) => p.destroy());
    const res = proto.ingestSnapshot(makeSnapshot({
      hostSession: '1',
      seq: 2,
      surfaceMode: 'full',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    }));
    assert.equal(res.applied, false);
    assert.equal(res.reason, 'destroyed');
    assert.equal(machine.getLastSnapshot().seq, 1, 'seq: 2 must NOT be applied to machine after listener called destroy()');
    assert.equal(proto.getStatus().lastSeenSeq, 1);
  }

  // 2) subscribe(newListener): existing listener destroys during first sync -> newListener must NOT be registered.
  {
    const { proto, machine } = setupPreLoadScenario((p) => p.destroy());
    const lateCalls = [];
    proto.subscribe((snap) => lateCalls.push(snap.seq));
    // Reconnect and push seq: 2 -> lateCalls must NOT fire because its subscribe() aborted on destroy().
    await proto.connect();
    machine.applyAuthoritativeSnapshot(makeSnapshot({
      hostSession: '1',
      seq: 2,
      surfaceMode: 'full',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    }));
    assert.deepEqual(lateCalls, [], 'listener passed to subscribe() must NOT register when first-sync listener called destroy()');
  }

  // 3) requestInitialSnapshotIfMissing(): listener destroys during first sync -> must NOT return cached:true.
  {
    const { proto, dispatched } = setupPreLoadScenario((p) => p.destroy());
    const res = await proto.requestInitialSnapshotIfMissing();
    assert.equal(res.accepted, false);
    assert.equal(res.reason, 'destroyed');
    assert.equal(res.cached, undefined);
    assert.equal(dispatched.length, 0);
  }

  // 4) connect(): listener destroys during first sync -> must NOT dispatch client-capabilities or set connected=true.
  {
    const { proto, dispatched } = setupPreLoadScenario((p) => p.destroy());
    await proto.connect();
    assert.equal(dispatched.length, 0, 'connect() must not dispatch commands after first-sync listener called destroy()');
    assert.equal(proto.getStatus().connected, false, 'connect() must not mark connected=true after destroy()');
  }

  // 5) ingestSnapshot(seq: 2) when listener calls destroy() + connect() (generation changes, destroyed=false) -> old ingest still aborts.
  {
    const { proto, machine } = setupPreLoadScenario((p) => {
      p.destroy();
      p.connect();
    });
    const res = proto.ingestSnapshot(makeSnapshot({
      hostSession: '1',
      seq: 2,
      surfaceMode: 'full',
      minimizedImplementation: 'external-ball-opacity-carrier',
      hostKind: 'standalone',
    }));
    assert.equal(res.applied, false);
    assert.equal(res.reason, 'destroyed');
    assert.equal(machine.getLastSnapshot().seq, 1, 'old generation ingest must abort even if listener immediately reconnected');
  }
});
