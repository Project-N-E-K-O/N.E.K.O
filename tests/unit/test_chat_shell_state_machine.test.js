'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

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
const { initChatHostInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));

const CHAT_HTML = fs.readFileSync(path.join(ROOT, 'templates/chat.html'), 'utf8').replace(/\r\n/g, '\n');
const ADAPTER_JS = flatDomainScript('static/app/app-chat-adapter.js').replace(/\r\n/g, '\n');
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
  const start = w.Date.now();
  w.Date.now = () => start + now;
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

  if (adapter) {
    w.eval(ADAPTER_JS);
  }
  const vmContext = dom.getInternalVMContext();
  page.parts = initChatHostInContext(vmContext);
  page.parts.waitForAssistantBubblesFlushed = () => Promise.resolve();
  if (options.galgameFetch) {
    w.fetch = options.galgameFetch;
  } else {
    page.parts.fetchPendingIcebreakerGalgameHandoffOrLatest = () => {
      page.galgameFetches += 1;
    };
  }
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

test('web and legacy desktop use a local audio lease without heartbeat timers', async (t) => {
  for (const web of [true, false]) {
    const page = await createHostPage(t, { web, sameWindow: false });
    const timeout = page.w.setTimeout;
    const scheduled = [];
    page.w.setTimeout = (callback, delay) => {
      scheduled.push(delay);
      return timeout(callback, delay);
    };
    page.parts.handleAudioMessageActiveChange(true, 'preview');
    await page.clock.advance(180000);
    assert.equal(page.parts.shellStateMachine.hasLease('audio-message'), true);
    assert.equal(scheduled.includes(60000), false);
    page.parts.handleAudioMessageActiveChange(false, 'idle');
    assert.equal(page.parts.shellStateMachine.hasLease('audio-message'), false);
  }
});

function audioHostFixture(dispatch) {
  const commands = [];
  const desktopHost = {
    chatSurface: {
      supportsSurfaceSnapshot: true,
      dispatchCommand(command) {
        if (command.owner !== 'audio-message') return { accepted: true };
        commands.push(command);
        return dispatch?.(command) ?? { accepted: true };
      },
    },
  };
  return { commands, desktopHost };
}

for (const sameWindow of [true, false]) {
  test(`active audio survives the desktop 120s TTL until completion (${sameWindow ? 'compact' : 'full'})`, async (t) => {
    const { desktopHost, commands } = audioHostFixture();
    const page = await createHostPage(t, { sameWindow, desktopHost, dataInitialMode: sameWindow ? 'compact' : 'full' });
    const report = page.parts.handleAudioMessageActiveChange;
    report(false, 'idle');
    assert.deepEqual(commands, [], 'an idle sibling must never release another window’s lease');
    report(true, 'recording');
    await page.clock.advance(5000);
    report(true, 'preview');
    await page.clock.advance(180000);
    const [record, ...renewals] = commands;
    assert.equal(record.kind, 'acquire-lease');
    assert.equal(record.desiredPresentation, 'expanded');
    assert.deepEqual(renewals.map(c => c.kind), Array(3).fill('renew-lease'));
    assert.ok(renewals.every(c => c.leaseId === record.leaseId && c.rendererSession === record.rendererSession));
    assert.deepEqual(commands.map(c => c.clientSeq), commands.map((_, i) => record.clientSeq + i));

    report(true, 'sending');
    await page.clock.advance(5000);
    report(true, 'preview'); // send failed, the draft is still active
    await page.clock.advance(60000);
    assert.equal(commands.length, 5);
    assert.equal(commands.at(-1).kind, 'renew-lease');
    assert.equal(commands.at(-1).leaseId, record.leaseId);
    report(false, 'idle');
    report(false, 'idle');
    await page.clock.advance(180000);
    assert.deepEqual(commands.slice(-2).map(c => [c.kind, c.leaseId]), [
      ['renew-lease', record.leaseId], ['release-lease', record.leaseId],
    ]);
  });
}

test('pending audio replies across phases cannot start a second timer or revive a released lease', async (t) => {
  const acquisition = deferred();
  const renewal = deferred();
  const { desktopHost, commands } = audioHostFixture(command => {
    if (command.kind === 'renew-lease') return renewal.promise;
    if (command.kind === 'acquire-lease' && commands.length === 1) return acquisition.promise;
  });
  const page = await createHostPage(t, { desktopHost });
  page.parts.handleAudioMessageActiveChange(true, 'recording');
  page.parts.handleAudioMessageActiveChange(true, 'preview');
  acquisition.resolve({ accepted: true });
  await page.clock.advance(180000);
  assert.deepEqual(commands.map(c => c.kind), ['acquire-lease', 'renew-lease']);
  assert.equal(commands.at(-1).leaseId, commands[0].leaseId);
  page.parts.handleAudioMessageActiveChange(false, 'idle');
  renewal.resolve({ accepted: true });
  await page.clock.advance(180000);
  assert.equal(commands.at(-1).kind, 'release-lease');
  assert.equal(commands.length, 3);
});

test('a transient audio renewal error retries the same lease and restores the normal heartbeat', async (t) => {
  let attempts = 0;
  const { desktopHost, commands } = audioHostFixture(command => {
    if (command.kind !== 'renew-lease') return;
    attempts++;
    if (attempts === 1) throw new Error('IPC unavailable');
    if (attempts === 3) return Promise.reject(new Error('IPC unavailable'));
  });
  const page = await createHostPage(t, { desktopHost });
  page.parts.handleAudioMessageActiveChange(true, 'preview');
  await page.clock.advance(64999);
  assert.equal(attempts, 1);
  await page.clock.advance(1);
  assert.equal(attempts, 2);
  await page.clock.advance(59999);
  assert.equal(attempts, 2);
  await page.clock.advance(5001);
  assert.equal(attempts, 4, 'each successful renewal resets the retry budget');
  await page.clock.advance(60000);
  assert.equal(attempts, 5);
  assert.deepEqual(commands.map(c => c.kind), ['acquire-lease', ...Array(5).fill('renew-lease')]);
  assert.ok(commands.every(c => c.leaseId === commands[0].leaseId && c.rendererSession === commands[0].rendererSession));
  assert.equal(new Set(commands.map(c => c.clientSeq)).size, commands.length);
});

test('audio retry stops before expiry, after repeated failures, or on a definitive rejection', async (t) => {
  for (const reason of [undefined, 'lease-not-found', 'stale-session']) {
    const { desktopHost, commands } = audioHostFixture(command => {
      if (command.kind === 'renew-lease') return { accepted: false, reason, error: new Error('IPC unavailable') };
    });
    const page = await createHostPage(t, { desktopHost });
    page.parts.handleAudioMessageActiveChange(true, 'preview');
    await page.clock.advance(300000);
    assert.equal(commands.length, reason ? 2 : 5);
    assert.ok(commands.slice(1).every(c => c.kind === 'renew-lease' && c.leaseId === commands[0].leaseId));
  }
  const late = deferred();
  const { desktopHost, commands } = audioHostFixture(c => c.kind === 'renew-lease' ? late.promise : undefined);
  const page = await createHostPage(t, { desktopHost });
  let now = 0;
  page.w.Date.now = () => now;
  page.parts.handleAudioMessageActiveChange(true, 'preview');
  await page.clock.advance(119000);
  now = 119000;
  late.reject(new Error('IPC timed out'));
  await page.clock.advance(120000);
  assert.equal(commands.length, 2, 'a delayed failure must not extend the original 120s retry window');
});

test('cancellation, explicit collapse, navigation and sibling takeover invalidate a pending audio retry', async (t) => {
  for (const change of ['idle', 'button', 'navigation', 'sibling']) {
    const { desktopHost, commands } = audioHostFixture(c => {
      if (c.kind === 'renew-lease') throw new Error('IPC unavailable');
    });
    const page = await createHostPage(t, { desktopHost, dataInitialMode: 'compact' });
    page.parts.handleAudioMessageActiveChange(true, 'preview');
    const snapshot = {
      protocolVersion: 1, seq: 1, surfaceMode: 'compact',
      ownerLease: { owner: 'audio-message', leaseId: commands[0].leaseId, desiredPresentation: 'expanded' },
    };
    page.parts.shellStateMachine.applyAuthoritativeSnapshot(snapshot);
    await page.clock.advance(61000);
    if (change === 'idle') page.parts.handleAudioMessageActiveChange(false, 'idle');
    if (change === 'button') assert.equal(page.parts.handleCompactMinimizeRequest(), true);
    if (change === 'navigation') page.w.dispatchEvent(new page.w.Event('pagehide'));
    if (change === 'sibling') page.parts.shellStateMachine.applyAuthoritativeSnapshot({
      ...snapshot, seq: 2, ownerLease: { ...snapshot.ownerLease, leaseId: 'sibling' },
    });
    await page.clock.advance(180000);
    assert.equal(commands.filter(c => c.kind === 'renew-lease').length, 1, change);
    assert.equal(commands.filter(c => c.kind === 'acquire-lease').length, 1, change);
  }
});

test('a phase change cannot strand the confirmed lease if another acquisition would fail', async (t) => {
  let acquired = false;
  const { desktopHost, commands } = audioHostFixture(command => {
    if (command.kind === 'acquire-lease') {
      if (acquired) throw new Error('replacement request failed before delivery');
      acquired = true;
    }
  });
  const page = await createHostPage(t, { desktopHost });
  const report = page.parts.handleAudioMessageActiveChange;
  report(true, 'recording');
  await page.clock.advance(20000);
  report(true, 'preview');
  await page.clock.advance(41000);
  report(false, 'idle');
  const id = commands[0].leaseId;
  assert.deepEqual(commands.map(c => [c.kind, c.leaseId]), [
    ['acquire-lease', id], ['renew-lease', id], ['release-lease', id],
  ]);
});

test('a delayed minimize handoff cannot authorize dismissal of a replacement draft', async (t) => {
  const { page, machine, commands, modes, report, snapshot } = await createAudioButtonPage(t, 'recording');
  let handoff;
  page.w.__nekoDesktopCompactBallHandoff = {
    requestCollapseHandoff(options) { handoff = options; return true; },
  };
  assert.equal(page.parts.handleCompactMinimizeRequest(), true);
  report(false, 'idle');
  report(true, 'preview');
  const nextId = commands.at(-1).leaseId;
  assert.notEqual(nextId, commands[0].leaseId);
  machine.applyAuthoritativeSnapshot({ ...snapshot, seq: 2, ownerLease: { ...snapshot.ownerLease, leaseId: nextId } });
  assert.equal(handoff.commit({ fallbackToLegacy: false }), false);
  assert.deepEqual(modes, []);
  await page.clock.advance(60000);
  assert.equal(commands.at(-1).kind, 'renew-lease');
  assert.equal(commands.at(-1).leaseId, nextId);
});

test('the same draft can finish its handoff before or after desktop carrier snapshots', async (t) => {
  for (const carrierReady of [false, true]) {
    const { page, machine, commands, modes, gate, report, snapshot } = await createAudioButtonPage(t, 'recording');
    let handoff;
    page.w.__nekoDesktopCompactBallHandoff = {
      requestCollapseHandoff(options) { handoff = options; return true; },
    };
    assert.equal(page.parts.handleCompactMinimizeRequest(), true);
    report(true, 'preview');
    if (carrierReady) {
      machine.applyAuthoritativeSnapshot({ ...snapshot, seq: 2, effectiveSurfaceMode: 'minimized' });
    }
    assert.equal(handoff.commit({ fallbackToLegacy: false }), undefined);
    assert.deepEqual(modes, ['user-button']);
    gate.resolve({ accepted: true, snapshot: { ...snapshot, seq: 3, ownerLease: null, effectiveSurfaceMode: 'minimized' } });
    await page.clock.advance(180000);
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease']);
  }
});

test('an opted-in audio handoff waits for its own ID and returns desktop refusal to the carrier', async (t) => {
  for (const outcome of ['accepted', 'rejected', 'replaced', 'lost-reply']) {
    const { page, machine, gate, report, snapshot, modeRequests } = await createAudioButtonPage(t, 'recording');
    let handoff;
    page.w.__nekoDesktopCompactBallHandoff = {
      requestCollapseHandoff(options) { handoff = options; return true; },
    };
    page.parts.handleCompactMinimizeRequest();
    const result = handoff.commit({ fallbackToLegacy: false, awaitResult: true });
    assert.equal(typeof result?.then, 'function');
    assert.equal(modeRequests[0].source, 'user-button');
    assert.equal(modeRequests[0].leaseId, snapshot.ownerLease.leaseId);
    if (outcome === 'replaced') {
      report(false, 'idle');
      report(true, 'preview');
    }
    const minimized = { ...snapshot, seq: 2, reason: 'presentation-change', basePresentation: 'minimized', effectiveSurfaceMode: 'minimized', ownerLease: null };
    if (outcome === 'lost-reply') {
      machine.applyAuthoritativeSnapshot(minimized);
      gate.reject(new Error('confirmation dropped'));
    } else {
      gate.resolve(outcome === 'rejected'
        ? { accepted: false, reason: 'lease-id-mismatch', snapshot }
        : { accepted: true, snapshot: minimized });
    }
    assert.equal(await result, outcome === 'accepted' || outcome === 'lost-reply', outcome);
  }
});

test('an old draft cannot reacquire on a phase change after losing ownership or an acquisition reply', async (t) => {
  for (const reason of ['sibling', 'lost-reply', 'lease-not-found']) {
    const { desktopHost, commands } = audioHostFixture(command => {
      if (reason === 'lost-reply' && command.kind === 'acquire-lease') throw new Error('IPC unavailable');
      if (reason === 'lease-not-found' && command.kind === 'renew-lease') {
        return { accepted: false, reason: 'lease-not-found' };
      }
    });
    const page = await createHostPage(t, { desktopHost });
    page.parts.handleAudioMessageActiveChange(true, 'starting');
    await flush();
    const minimized = reason === 'lease-not-found';
    page.parts.shellStateMachine.applyAuthoritativeSnapshot({
      protocolVersion: 1, seq: 1, surfaceMode: 'compact', effectiveSurfaceMode: minimized ? 'minimized' : 'compact',
      ownerLease: minimized ? null : { owner: 'audio-message', leaseId: 'sibling' },
    });
    await page.clock.advance(65000);
    page.parts.handleAudioMessageActiveChange(true, 'recording');
    await flush();
    assert.equal(commands.filter(c => c.kind === 'acquire-lease').length, 1, reason);
  }
});

test('the authoritative collapse broadcast can finish a targeted handoff before the button reply', async (t) => {
  for (const cause of ['confirmed', 'game', 'owner-retained', 'lease-change', 'peer']) {
    const { page, machine, commands, gate, snapshot } = await createAudioButtonPage(t, 'preview');
    let handoff;
    page.w.__nekoDesktopCompactBallHandoff = {
      requestCollapseHandoff(options) { handoff = options; return true; },
    };
    page.parts.handleCompactMinimizeRequest();
    const result = handoff.commit({ fallbackToLegacy: false, awaitResult: true });
    let completed;
    void result.then(value => { completed = value; });
    const ownerLease = cause === 'owner-retained' ? snapshot.ownerLease
      : cause === 'peer' ? { ...snapshot.ownerLease, leaseId: 'other-window' }
      : cause === 'game' ? { owner: 'game', desiredPresentation: 'minimized' } : null;
    machine.applyAuthoritativeSnapshot({
      ...snapshot, seq: 2, reason: cause === 'lease-change' ? 'lease-change' : 'presentation-change',
      basePresentation: 'minimized', effectiveSurfaceMode: 'minimized', ownerLease,
    });
    await page.clock.advance(2500);
    const confirmed = cause === 'confirmed' || cause === 'game';
    if (confirmed) assert.equal(completed, true, cause);
    else assert.notEqual(completed, true, cause);
    gate.resolve({ accepted: false, reason: 'lease-blocked' });
    assert.equal(await result, confirmed, cause);
    if (confirmed) {
      await page.clock.advance(120000);
      assert.deepEqual(commands.map(c => c.kind), ['acquire-lease']);
    }
  }
});

test('a lost collapse reply still permits an explicit restore after a confirmed minimized broadcast', async (t) => {
  const { page, machine, commands, gate, restore, snapshot } = await createAudioButtonPage(t, 'preview', false, c => {
    if (c.kind === 'renew-lease') return { accepted: false, reason: 'lease-not-found' };
  });
  await page.clock.advance(59750);
  assert.equal(page.parts.handleCompactMinimizeRequest(), true);
  machine.applyAuthoritativeSnapshot({ ...snapshot, seq: 2, ownerLease: null, reason: 'presentation-change',
    basePresentation: 'minimized', effectiveSurfaceMode: 'minimized' });
  await page.clock.advance(1500);
  gate.reject(new Error('collapse reply lost in transit'));
  await page.clock.advance(120000);
  assert.equal(machine.isMinimized(), true);
  assert.deepEqual(commands.map(c => c.kind), ['acquire-lease']);
  page.parts.getMinimizeButton().click();
  restore.resolve({ accepted: true, snapshot: { ...snapshot, seq: 3, ownerLease: null } });
  await page.clock.advance(60000);
  assert.deepEqual(commands.slice(1).map(c => c.kind), ['acquire-lease', 'renew-lease']);
  assert.notEqual(commands[1].leaseId, commands[0].leaseId);
});

test('a slow successful audio reply schedules the next renewal before the original expiry', async (t) => {
  for (const late of [61000, 120000]) {
    const grant = deferred();
    const { desktopHost, commands } = audioHostFixture(c => c.kind === 'acquire-lease' ? grant.promise : undefined);
    const page = await createHostPage(t, { desktopHost });
    let now = 0;
    page.w.Date.now = () => now;
    page.parts.handleAudioMessageActiveChange(true, 'preview');
    await page.clock.advance(late);
    now = late;
    grant.resolve({ accepted: true });
    await page.clock.advance(late < 120000 ? 120000 - late - 1 : 120000);
    assert.equal(commands.length, late < 120000 ? 2 : 1);
  }
});

test('another idle retries only the failed release ID, including idle during delivery', async (t) => {
  for (const sameTick of [false, true]) {
    let attempts = 0;
    const { desktopHost, commands } = audioHostFixture(c => {
      if (c.kind === 'release-lease' && ++attempts === 1) throw new Error('failed before sending');
    });
    const page = await createHostPage(t, { desktopHost });
    const report = page.parts.handleAudioMessageActiveChange;
    report(true, 'preview');
    await page.clock.advance(10000);
    report(false, 'idle');
    if (!sameTick) {
      await page.clock.advance(60000);
      assert.equal(commands.length, 2, 'no heartbeat or automatic retry after idle');
    }
    report(false, 'idle');
    await flush();
    report(false, 'idle');
    await page.clock.advance(180000);
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease', 'release-lease', 'release-lease']);
    assert.ok(commands.every(c => c.leaseId === commands[0].leaseId));
    assert.notEqual(commands[1].clientSeq, commands[2].clientSeq);
  }
});

test('a stale or definitively rejected audio release never follows another draft or document', async (t) => {
  for (const reason of ['new-draft', 'sibling', 'navigation', 'mismatch', 'epoch']) {
    const first = deferred();
    const { desktopHost, commands } = audioHostFixture(c => {
      if (c.kind === 'release-lease' && commands.length === 2) return first.promise;
    });
    const page = await createHostPage(t, { desktopHost });
    const machine = page.parts.shellStateMachine;
    const report = page.parts.handleAudioMessageActiveChange;
    machine.applyAuthoritativeSnapshot({ protocolVersion: 1, seq: 1, epoch: 1, surfaceMode: 'compact' });
    report(true, 'preview');
    await flush();
    report(false, 'idle');
    if (reason === 'new-draft') {
      report(true, 'recording');
      await flush();
      report(false, 'idle');
    }
    if (reason === 'navigation') {
      page.w.dispatchEvent(new page.w.Event('pagehide'));
      page.w.dispatchEvent(new page.w.Event('pageshow'));
    }
    if (reason === 'sibling' || reason === 'epoch') machine.applyAuthoritativeSnapshot({
      protocolVersion: 1, seq: 2, epoch: reason === 'epoch' ? 2 : 1, surfaceMode: 'compact',
      ownerLease: reason === 'sibling' ? { owner: 'audio-message', leaseId: 'other-window' } : null,
    });
    if (reason === 'mismatch') first.resolve({ accepted: false, reason: 'lease-id-mismatch' });
    else first.reject(new Error('connection dropped'));
    await flush();
    report(false, 'idle');
    await page.clock.advance(120000);
    const releases = commands.filter(c => c.kind === 'release-lease');
    assert.deepEqual(releases.map(c => c.leaseId), commands.filter(c => c.kind === 'acquire-lease').map(c => c.leaseId), reason);
  }
});

function ballReceipt(modeRequests) {
  const { rendererSession, clientSeq } = modeRequests.at(-1);
  return { rendererSession, clientSeq };
}

test('a confirmed restore waits for a higher lease without displacing a hidden audio draft', async (t) => {
  for (const change of ['tutorial', 'theater', 'push', 'sibling', 'hidden', 'full', 'refold', 'idle', 'new-draft']) {
    const { page, machine, commands, modeRequests, restore, expanded, report } = await dismissedAudioPage(t);
    page.parts.getMinimizeButton().click();
    const higher = {
      ...expanded, reason: 'mode-change', basePresentation: 'expanded', compactPresentation: 'expanded',
      ownerLease: { owner: change === 'theater' ? 'theater' : 'tutorial', leaseId: 'high' },
    };
    if (change === 'push') {
      // The tutorial can win before the click reaches the main process.
      machine.applyAuthoritativeSnapshot({ ...higher, reason: 'lease-change' });
      higher.seq++;
      machine.applyAuthoritativeSnapshot({ ...higher, ballRestore: ballReceipt(modeRequests) });
      restore.reject(new Error('restore reply lost'));
    } else {
      restore.resolve({ accepted: true, snapshot: higher });
    }
    await flush();
    assert.equal(commands.length, 1, 'a higher lease might conceal another window’s audio draft');
    const stillHigh = { ...higher, seq: higher.seq + 1, reason: 'bounds-change' };
    if (change === 'sibling') stillHigh.ownerLease = { owner: 'audio-message', leaseId: 'peer' };
    if (change === 'hidden') stillHigh.visible = false;
    if (change === 'full') stillHigh.effectiveSurfaceMode = 'full';
    if (change === 'refold') stillHigh.effectiveSurfaceMode = 'minimized';
    machine.applyAuthoritativeSnapshot(stillHigh);
    if (change === 'idle' || change === 'new-draft') report(false, 'idle');
    if (change === 'new-draft') report(true, 'recording');
    await flush();
    machine.applyAuthoritativeSnapshot({ ...expanded, seq: stillHigh.seq + 1, reason: 'lease-change' });
    await page.clock.advance(60000);
    const shouldRun = ['tutorial', 'theater', 'push', 'new-draft'].includes(change);
    assert.deepEqual(commands.map(c => c.kind), shouldRun
      ? ['acquire-lease', 'acquire-lease', 'renew-lease']
      : ['acquire-lease'], change);
    if (change === 'new-draft') assert.match(commands[1].leaseId, /^audio-message:recording:/);
  }
});

test('an explicit restore can use the matching desktop transition when the reply is lost or precedes it', async (t) => {
  for (const order of ['lost', 'accepted-first', 'error-first', 'hanging']) {
    const { page, machine, commands, modeRequests, restore, expanded } = await dismissedAudioPage(t);
    page.parts.getMinimizeButton().click();
    if (order === 'accepted-first' || order === 'error-first') {
      if (order === 'accepted-first') restore.resolve({ accepted: true });
      else restore.reject(new Error('lost invoke reply'));
      await flush();
      assert.equal(commands.length, 1);
    }
    machine.applyAuthoritativeSnapshot({
      ...expanded, reason: 'mode-change', basePresentation: 'expanded', compactPresentation: 'expanded',
      ...(order === 'accepted-first' ? {} : { ballRestore: ballReceipt(modeRequests) }),
    });
    if (order === 'lost') restore.reject(new Error('lost invoke reply'));
    await page.clock.advance(60000);
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease', 'acquire-lease', 'renew-lease'], order);
    assert.notEqual(commands[0].leaseId, commands[1].leaseId);
    assert.equal(commands[1].leaseId, commands[2].leaseId);
  }
});

for (const change of ['matched', 'legacy', 'ack-first', 'consecutive', 'coalesced', 'gap-matched', 'gap-legacy',
  'wrong', 'lost-legacy', 'new-draft']) {
  test(`folded bounds cannot settle an in-flight ball restore (${change})`, async (t) => {
    const { page, machine, commands, modeRequests, restore, expanded, report } = await dismissedAudioPage(t);
    page.parts.getMinimizeButton().click();
    const ballRestore = ballReceipt(modeRequests);
    // A gap before the bounds update may mean the preload coalesced
    // snapshots. A legacy page cannot prove that no intervening fold occurred.
    const seq = change === 'coalesced' || change === 'consecutive' ? 4 : 3;
    if (change === 'ack-first') {
      restore.resolve({ accepted: true });
      await flush();
    }
    const bounds = {
      ...expanded, seq, reason: 'bounds-change', effectiveSurfaceMode: 'minimized',
      basePresentation: 'minimized', compactPresentation: 'minimized-self-ball',
    };
    if (change === 'consecutive') machine.applyAuthoritativeSnapshot({ ...bounds, seq: 3 });
    machine.applyAuthoritativeSnapshot(bounds);
    if (change === 'lost-legacy') restore.reject(new Error('not delivered'));
    else if (change !== 'ack-first') restore.resolve({ accepted: true });
    await flush();
    assert.equal(commands.length, 1, 'bounds alone cannot reacquire');
    if (change === 'new-draft') {
      report(false, 'idle');
      report(true, 'recording');
    }
    const frame = {
      ...expanded, seq: seq + (change.startsWith('gap-') ? 3 : 1), reason: 'mode-change',
      basePresentation: 'expanded', compactPresentation: 'expanded',
    };
    if (change === 'wrong') frame.ballRestore = { ...ballRestore, clientSeq: ballRestore.clientSeq + 1 };
    else if (change.endsWith('matched') || change === 'new-draft') frame.ballRestore = ballRestore;
    machine.applyAuthoritativeSnapshot(frame);
    await page.clock.advance(60000);
    const resumed = ['matched', 'legacy', 'ack-first', 'consecutive', 'gap-matched', 'new-draft'].includes(change);
    assert.deepEqual(commands.map(c => c.kind), resumed
      ? ['acquire-lease', 'acquire-lease', 'renew-lease'] : ['acquire-lease']);
    if (resumed) {
      assert.equal(commands[1].onlyIfVacant, change === 'new-draft' ? undefined : true);
      assert.equal(commands[2].leaseId, commands[1].leaseId);
    }
  });
}

test('an unacknowledged click cannot turn unrelated desktop snapshots into a restore', async (t) => {
  for (const change of ['unmarked', 'wrong-window', 'wrong-click', 'gap', 'geometry', 'passive',
    'not-visible', 'uncertain', 'preparing', 'superseded', 'sibling']) {
    const { page, machine, commands, modeRequests, restore, expanded } = await dismissedAudioPage(t);
    page.parts.getMinimizeButton().click();
    const ballRestore = ballReceipt(modeRequests);
    restore.reject(new Error('delivery uncertain'));
    await flush();
    if (change === 'superseded') page.parts.setChatSurfaceMode('compact', { source: 'programmatic' });
    const frame = { ...expanded, reason: 'mode-change', basePresentation: 'expanded', compactPresentation: 'expanded' };
    if (change !== 'unmarked' && change !== 'gap') frame.ballRestore = ballRestore;
    if (change === 'wrong-window') frame.ballRestore.rendererSession = 'other-document';
    if (change === 'wrong-click') frame.ballRestore.clientSeq++;
    if (change === 'gap') frame.seq += 2;
    if (change === 'geometry') frame.reason = 'bounds-change';
    if (change === 'passive') frame.reason = 'presentation-change';
    if (change === 'not-visible') frame.visible = false;
    if (change === 'uncertain') delete frame.ownerLease;
    if (change === 'preparing') Object.assign(frame, { basePresentation: 'minimized', compactPresentation: 'restoring' });
    machine.applyAuthoritativeSnapshot(frame);
    if (change === 'sibling') machine.applyAuthoritativeSnapshot({
      ...frame, seq: frame.seq + 1, ownerLease: { owner: 'audio-message', leaseId: 'another-window' },
    });
    await page.clock.advance(120000);
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease'], change);
  }
});

test('audio heartbeat respects a desktop revocation and does not re-open a minimized surface', async (t) => {
  const { desktopHost, commands } = audioHostFixture(command => {
    if (command.kind === 'renew-lease') return { accepted: false, reason: 'lease-not-found' };
  });
  const page = await createHostPage(t, { desktopHost });
  page.parts.handleAudioMessageActiveChange(true, 'preview');
  await page.clock.advance(240000);
  assert.deepEqual(commands.map(c => c.kind), ['acquire-lease', 'renew-lease']);
});

test('audio callbacks do not follow navigation or dispatch to a replacement desktop host', async (t) => {
  for (const change of ['navigation', 'desktop', 'pet']) {
    const { desktopHost, commands } = audioHostFixture();
    const replacement = audioHostFixture();
    const page = await createHostPage(t, { desktopHost });
    page.parts.handleAudioMessageActiveChange(true, 'preview');
    await page.clock.advance(50000);
    if (change === 'navigation') page.w.dispatchEvent(new page.w.Event('pagehide'));
    if (change === 'desktop') page.w.nekoDesktopHost = replacement.desktopHost;
    if (change === 'pet') {
      page.w.__NEKO_IS_ELECTRON_PET__ = true;
      page.w.document.body.classList.remove('electron-chat-window');
    }
    await page.clock.advance(140000);
    page.parts.handleAudioMessageActiveChange(false, 'idle');
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease']);
    assert.deepEqual(replacement.commands, []);
  }
});

test('late audio replies cannot apply snapshots to another desktop host', async (t) => {
  for (const pendingKind of ['acquire-lease', 'renew-lease', 'release-lease']) {
    const pending = deferred();
    const { desktopHost, commands } = audioHostFixture(command => {
      if (command.kind === pendingKind) return pending.promise;
    });
    const page = await createHostPage(t, { desktopHost });
    const machine = page.parts.shellStateMachine;
    page.parts.handleAudioMessageActiveChange(true, 'preview');
    if (pendingKind === 'renew-lease') await page.clock.advance(60000);
    if (pendingKind === 'release-lease') page.parts.handleAudioMessageActiveChange(false, 'idle');
    assert.equal(commands.at(-1).kind, pendingKind);

    const next = audioHostFixture();
    page.w.nekoDesktopHost = next.desktopHost;
    const oldSeq = machine.getState().lastSnapshotSeq;
    pending.resolve({ accepted: true, snapshot: { protocolVersion: 1, seq: oldSeq + 10, surfaceMode: 'minimized' } });
    await page.clock.advance(120000);
    assert.equal(machine.getState().lastSnapshotSeq, oldSeq, pendingKind);
    assert.deepEqual(next.commands, []);
  }
});

test('moving the same renderer between pet, screen and game keeps its audio renewal and release', async (t) => {
  for (const hostKind of ['pet', 'screen', 'game']) {
    const { desktopHost, commands } = audioHostFixture();
    const page = await createHostPage(t, { desktopHost });
    const machine = page.parts.shellStateMachine;
    const snapshot = { protocolVersion: 1, seq: 1, surfaceMode: 'compact', hostSession: 'a', epoch: 1, hostKind: 'pet' };
    assert.ok(machine.applyAuthoritativeSnapshot(snapshot).applied);
    page.parts.handleAudioMessageActiveChange(true, 'preview');
    await page.clock.advance(20000);
    assert.ok(machine.applyAuthoritativeSnapshot({
      ...snapshot, seq: 2, hostKind, displayId: 'second', reason: 'bounds-change',
      bounds: { x: 1222, y: 111, width: 350, height: 72 },
    }).applied);
    assert.equal(machine.getState().hostKind, hostKind);
    await page.clock.advance(41000);
    const id = commands[0].leaseId;
    assert.deepEqual(commands.map(c => [c.kind, c.leaseId]), [
      ['acquire-lease', id], ['renew-lease', id],
    ], hostKind);
    page.parts.handleAudioMessageActiveChange(false, 'idle');
    await page.clock.advance(180000);
    assert.deepEqual(commands.slice(2).map(c => [c.kind, c.leaseId]), [['release-lease', id]], hostKind);
  }
});

test('desktop host session changes and failed acquisition retire audio renewal', async (t) => {
  for (const change of ['hostSession', 'epoch', 'failed']) {
    const { desktopHost, commands } = audioHostFixture(() => {
      if (change === 'failed') throw new Error('renderer destroyed');
    });
    const page = await createHostPage(t, { desktopHost });
    const machine = page.parts.shellStateMachine;
    const identity = change === 'epoch' ? { epoch: 1 } : { hostSession: 'a' };
    const snapshot = { protocolVersion: 1, seq: 1, surfaceMode: 'compact', ...identity, hostKind: 'pet' };
    assert.ok(machine.applyAuthoritativeSnapshot(snapshot).applied);
    page.parts.handleAudioMessageActiveChange(true, 'preview');
    await page.clock.advance(50000);
    if (change !== 'failed') {
      const changed = { ...snapshot, seq: 2, [change]: change === 'epoch' ? 2 : 'b' };
      assert.ok(machine.applyAuthoritativeSnapshot(changed).applied);
    }
    await page.clock.advance(140000);
    if (change !== 'failed') page.parts.handleAudioMessageActiveChange(false, 'idle');
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease'], change);
  }
});

async function createAudioButtonPage(t, phase, handoff = false, leaseReply) {
  const { desktopHost, commands } = audioHostFixture(leaseReply);
  const modes = [];
  const modeRequests = [];
  const gate = deferred();
  const restore = deferred();
  const dispatch = desktopHost.chatSurface.dispatchCommand;
  desktopHost.chatSurface.dispatchCommand = command => {
    if (command.kind !== 'request-surface-mode') return dispatch(command);
    modes.push(command.source);
    modeRequests.push(command);
    if (command.mode === 'compact') return restore.promise;
    return command.source === 'user-button' ? gate.promise : { accepted: false, reason: 'lease-blocked' };
  };
  const page = await createHostPage(t, { desktopHost, dataInitialMode: 'compact' });
  if (handoff) {
    page.w.__nekoDesktopCompactBallHandoff = {
      requestCollapseHandoff({ commit }) { commit({ fallbackToLegacy: false }); return true; },
    };
  }
  const machine = page.parts.shellStateMachine;
  const report = page.parts.handleAudioMessageActiveChange;
  report(true, phase);
  await flush();
  const snapshot = {
    protocolVersion: 1, seq: 1, surfaceMode: 'compact', visible: true,
    ownerLease: { owner: 'audio-message', leaseId: commands[0].leaseId, desiredPresentation: 'expanded' },
  };
  assert.ok(machine.applyAuthoritativeSnapshot(snapshot).applied);
  return { page, machine, commands, modes, modeRequests, gate, restore, report, snapshot };
}

async function dismissedAudioPage(t, phase = 'preview', leaseReply) {
  const fixture = await createAudioButtonPage(t, phase, false, leaseReply);
  const { page, gate, snapshot } = fixture;
  assert.equal(page.parts.handleCompactMinimizeRequest(), true);
  gate.resolve({ accepted: true, snapshot: {
    ...snapshot, seq: 2, ownerLease: null, effectiveSurfaceMode: 'minimized',
  } });
  await flush();
  assert.equal(fixture.machine.isMinimized(), true);
  return { ...fixture, expanded: { ...snapshot, seq: 3, ownerLease: null, effectiveSurfaceMode: 'compact' } };
}

test('a restore and its retry cannot replace a newer draft that arrived in transit', async (t) => {
  for (const retry of [false, true]) {
    let acquires = 0;
    const { page, commands, restore, expanded, report } = await dismissedAudioPage(t, 'preview', command => {
      if (command.kind !== 'acquire-lease' || ++acquires === 1) return;
      if (retry && acquires === 2) throw new Error('dropped before delivery');
      if (acquires === (retry ? 3 : 2)) return { accepted: false, reason: 'lease-id-mismatch' };
    });
    page.parts.getMinimizeButton().click();
    restore.resolve({ accepted: true, snapshot: expanded });
    await flush();
    if (retry) {
      report(true, 'sending');
      await flush();
      assert.equal(commands[2].leaseId, commands[1].leaseId);
    }
    assert.equal(commands[0].onlyIfVacant, undefined);
    assert.equal(commands.length, retry ? 3 : 2);
    for (const c of commands.slice(1)) assert.equal(c.onlyIfVacant, true);
    report(true, 'preview');
    await page.clock.advance(60000);
    assert.equal(commands.length, retry ? 3 : 2, 'a rejected restore cannot renew or reacquire');
    report(false, 'idle');
    report(true, 'recording');
    await flush();
    assert.equal(commands.at(-1).kind, 'acquire-lease');
    assert.equal(commands.at(-1).onlyIfVacant, undefined);
    assert.notEqual(commands.at(-1).leaseId, commands[1].leaseId);
  }
});

test('an acknowledged ball click protects the retained draft even without another phase notification', async (t) => {
  for (const phase of ['preview', 'recording']) {
    const { page, report, machine, commands, modes, restore, expanded } = await dismissedAudioPage(t, phase);
    page.parts.getMinimizeButton().click();
    assert.deepEqual(modes, ['user-button', 'user-ball-click']);
    if (phase === 'recording') report(true, 'preview');
    machine.applyAuthoritativeSnapshot(expanded); // broadcast can arrive before the command reply
    assert.equal(commands.length, 1);
    restore.resolve({ accepted: true, snapshot: expanded });
    await page.clock.advance(180000);
    const [, resumed, ...renewals] = commands;
    assert.equal(resumed.kind, 'acquire-lease');
    assert.match(resumed.leaseId, /^audio-message:preview:/);
    assert.notEqual(resumed.leaseId, commands[0].leaseId);
    assert.deepEqual(renewals.map(c => c.kind), Array(3).fill('renew-lease'));
    assert.ok(renewals.every(c => c.leaseId === resumed.leaseId));
    report(false, 'idle');
    assert.equal(commands.at(-1).kind, 'release-lease');
    assert.equal(commands.at(-1).leaseId, resumed.leaseId);
  }
});

test('a renewal rejected during collapse does not decide the pending user action', async (t) => {
  for (const accepted of [true, false]) {
    const { page, machine, commands, gate, restore, report, snapshot } =
      await createAudioButtonPage(t, 'preview', false, command => {
        if (command.kind === 'renew-lease') return { accepted: false, reason: 'lease-not-found' };
      });
    await page.clock.advance(59750);
    assert.equal(page.parts.handleCompactMinimizeRequest(), true);
    const minimized = { ...snapshot, seq: 2, ownerLease: null, effectiveSurfaceMode: 'minimized' };
    machine.applyAuthoritativeSnapshot(minimized);
    await page.clock.advance(1500);
    assert.equal(commands.at(-1).kind, 'renew-lease');
    report(true, 'sending');
    gate.resolve({ accepted, snapshot: minimized });
    await flush();
    page.parts.getMinimizeButton().click();
    restore.resolve({ accepted: true, snapshot: { ...snapshot, seq: 3, ownerLease: null } });
    await flush();
    assert.deepEqual(commands.map(c => c.kind), accepted
      ? ['acquire-lease', 'renew-lease', 'acquire-lease']
      : ['acquire-lease', 'renew-lease']);
  }
});

test('an external ball can report restoring before the explicit request arrives', async (t) => {
  const { page, machine, commands, restore, expanded } = await dismissedAudioPage(t);
  machine.applyAuthoritativeSnapshot({ ...expanded, compactPresentation: 'restoring' });
  assert.equal(machine.getSurfaceMode(), 'compact');
  await page.clock.advance(10);
  assert.equal(commands.length, 1, 'a restoring snapshot alone does not grant a lease');
  page.parts.setChatSurfaceMode('compact', { source: 'user-ball-click' });
  restore.resolve({ accepted: true, snapshot: { ...expanded, seq: 4, compactPresentation: 'expanded' } });
  await page.clock.advance(60000);
  assert.deepEqual(commands.map(c => c.kind), ['acquire-lease', 'acquire-lease', 'renew-lease']);
});

test('a confirmed external restore can leave presentation restoring until native handoff finishes', async (t) => {
  for (const response of ['attached', 'lost']) {
    const { page, machine, commands, modeRequests, restore, expanded } = await dismissedAudioPage(t);
    machine.applyAuthoritativeSnapshot({
      ...expanded, reason: 'presentation-change', basePresentation: 'minimized', compactPresentation: 'restoring',
    });
    assert.equal(machine.getSurfaceMode(), 'compact');
    await page.clock.advance(10);
    assert.equal(commands.length, 1, 'the preparatory snapshot alone does not grant a lease');
    page.parts.setChatSurfaceMode('compact', { source: 'user-ball-click' });
    const frame = { ...expanded, seq: 4, reason: 'mode-change', basePresentation: 'expanded', compactPresentation: 'restoring' };
    if (response === 'attached') {
      restore.resolve({ accepted: true, snapshot: frame });
    } else {
      machine.applyAuthoritativeSnapshot({ ...frame, ballRestore: ballReceipt(modeRequests) });
      restore.reject(new Error('lost restore reply'));
    }
    await page.clock.advance(60000);
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease', 'acquire-lease', 'renew-lease'], response);
  }
});

test('a second fold invalidates a late ball reply even after passive expansion, unlike a geometry change', async (t) => {
  for (const refold of [false, true]) {
    const { page, machine, commands, restore, expanded } = await dismissedAudioPage(t);
    page.parts.getMinimizeButton().click();
    machine.applyAuthoritativeSnapshot(expanded);
    if (refold) {
      machine.applyAuthoritativeSnapshot({ ...expanded, seq: 4, effectiveSurfaceMode: 'minimized' });
    }
    machine.applyAuthoritativeSnapshot({ ...expanded, seq: 5, hostKind: 'screen' });
    restore.resolve({ accepted: true, snapshot: expanded });
    await page.clock.advance(60000);
    assert.deepEqual(commands.map(c => c.kind), refold
      ? ['acquire-lease']
      : ['acquire-lease', 'acquire-lease', 'renew-lease']);
  }
});

test('an automatic expansion or stale ball reply cannot reclaim a dismissed draft', async (t) => {
  for (const change of ['automatic', 'rejected', 'no-confirmation', 'refold', 'sibling', 'cancel', 'navigation', 'desktop']) {
    const { page, report, machine, commands, restore, expanded } = await dismissedAudioPage(t);
    const replacement = audioHostFixture();
    const source = change === 'automatic' ? 'programmatic' : 'user-ball-click';
    page.parts.setChatSurfaceMode('compact', { source });
    if (change === 'cancel') report(false, 'idle');
    if (change === 'navigation') page.w.dispatchEvent(new page.w.Event('pagehide'));
    if (change === 'desktop') page.w.nekoDesktopHost = replacement.desktopHost;
    if (change === 'refold') machine.applyAuthoritativeSnapshot({ ...expanded, seq: 4, effectiveSurfaceMode: 'minimized' });
    if (change === 'sibling') machine.applyAuthoritativeSnapshot({
      ...expanded, seq: 4, ownerLease: { owner: 'audio-message', leaseId: 'another-window' },
    });
    restore.resolve({
      accepted: change !== 'rejected',
      snapshot: change === 'no-confirmation' ? null : expanded,
    });
    await page.clock.advance(180000);
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease'], change);
    assert.deepEqual(replacement.commands, []);
  }
});

test('only the draft owner\'s compact button may dismiss an audio lease, across both collapse paths', async (t) => {
  for (const handoff of [false, true]) {
    const { page, machine, commands, modes, gate, report, snapshot } =
      await createAudioButtonPage(t, handoff ? 'recording' : 'preview', handoff);
    page.parts.setChatSurfaceMode('minimized', { owner: 'game' });
    page.parts.setChatSurfaceMode('minimized', { owner: 'idle-dock' });
    assert.equal(page.parts.handleCompactMinimizeRequest(), true);
    assert.deepEqual(modes, ['programmatic', 'programmatic', 'user-button']);
    if (handoff) report(true, 'preview'); // the recording ends before the host replies
    gate.resolve({ accepted: true, snapshot: {
      ...snapshot, seq: 2, effectiveSurfaceMode: 'minimized', ownerLease: null,
    } });
    await flush();
    report(true, 'sending');
    report(true, 'preview'); // failed send keeps the same draft
    await page.clock.advance(180000);
    assert.equal(machine.isMinimized(), true);
    assert.equal(page.parts.state.audioMessageActive, true);
    assert.deepEqual(commands.map(c => c.kind), ['acquire-lease']);

    report(false, 'idle');
    machine.applyAuthoritativeSnapshot({ ...snapshot, seq: 3, ownerLease: null });
    report(true, 'recording');
    await page.clock.advance(60000);
    assert.deepEqual(commands.slice(1).map(c => c.kind), ['acquire-lease', 'renew-lease']);
    assert.notEqual(commands.at(-1).leaseId, commands[0].leaseId);
  }
});

test('a rejected button request preserves audio activity and cannot dismiss another renderer\'s draft', async (t) => {
  const { page, machine, commands, modes, gate, report, snapshot } = await createAudioButtonPage(t, 'recording');
  assert.equal(page.parts.handleCompactMinimizeRequest(), true);
  report(true, 'preview');
  assert.equal(commands.length, 1, 'a pending button retains the draft lease across phases');
  gate.resolve({ accepted: false, reason: 'lease-blocked', snapshot });
  await page.clock.advance(60000);
  assert.deepEqual(commands.map(c => c.kind), ['acquire-lease', 'renew-lease']);
  assert.equal(commands.at(-1).leaseId, commands[0].leaseId);

  machine.applyAuthoritativeSnapshot({
    ...snapshot, seq: 2, ownerLease: { ...snapshot.ownerLease, leaseId: 'another-window' },
  });
  assert.equal(page.parts.handleCompactMinimizeRequest(), true);
  assert.deepEqual(modes, ['user-button', 'programmatic']);
});

test('a late button rejection cannot replay a deferred phase over a sibling lease', async (t) => {
  const { page, machine, commands, gate, report, snapshot } = await createAudioButtonPage(t, 'recording');
  assert.equal(page.parts.handleCompactMinimizeRequest(), true);
  report(true, 'preview');
  machine.applyAuthoritativeSnapshot({
    ...snapshot, seq: 2, ownerLease: { ...snapshot.ownerLease, leaseId: 'another-window' },
  });
  gate.resolve({ accepted: false, reason: 'lease-blocked', snapshot });
  await page.clock.advance(180000);
  report(false, 'idle');
  assert.deepEqual(commands.map(c => c.kind), ['acquire-lease']);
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
  assert.equal(page.overlay.hidden, true, 'visible:false snapshot must hide overlay in DOM');
  assert.equal(page.w.document.body.classList.contains('react-chat-window-open'), false);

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

test('authoritative snapshot mode: eager pre-open listener, zero optimistic reveal on hide-all, restorable guard, lease/compact convergence, and rapid DOM reconciliation', async (t) => {
  const dispatchedCommands = [];
  let overlayHiddenAtDispatch = null;
  let pageRef = null;
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => null,
      dispatchCommand: async (command) => {
        dispatchedCommands.push(command);
        if (command.kind === 'request-open') {
          overlayHiddenAtDispatch = pageRef ? pageRef.overlay.hidden : null;
          return {
            accepted: false,
            reason: 'suppressed',
            snapshot: {
              protocolVersion: 1,
              seq: 21,
              reason: 'suppress-change',
              visible: false,
              renderActive: false,
              surfaceMode: 'full',
              basePresentation: 'minimized',
              compactPresentation: 'minimized-self-ball',
              effectiveSurfaceMode: 'minimized',
              minimizedImplementation: 'same-window-page-ball',
              suppressions: ['hide-all'],
              ownerLease: null,
              hostKind: 'pet',
            },
          };
        }
        return { accepted: true };
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  pageRef = page;
  const host = page.w.reactChatWindowHost;
  const machine = page.parts.shellStateMachine;

  // 1) Eager listener attached on bootstrap catches snapshot pushed BEFORE any openWindow() call.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 20,
      visible: false,
      renderActive: false,
      surfaceMode: 'full',
      effectiveSurfaceMode: 'minimized',
      suppressions: ['hide-all'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(host.getShellState().lastSnapshotSeq, 20);
  assert.equal(host.getShellState().lastRestorableSurfaceMode, 'full');
  assert.equal(page.overlay.hidden, true);
  assert.equal(page.openedCount, 0);
  assert.equal(page.galgameFetches, 0);

  // 2) All 3 local lastRestorableSurfaceMode write paths are blocked under authoritative snapshot mode.
  page.parts.lastRestorableChatSurfaceMode = 'compact';
  machine.applyInitialSurfaceMode('compact');
  machine.applyViewPropsSurfaceMode('compact', { isSameWindowHost: true });
  assert.equal(host.getShellState().lastRestorableSurfaceMode, 'full');
  assert.equal(page.parts.lastRestorableChatSurfaceMode, 'full');

  // 3) openWindow rejected by hide-all: NO optimistic overlay reveal (not even a 1-frame flash during dispatch), NO opened event, NO galgame fetch.
  const openRes = await host.openWindow({ source: 'user' });
  await flush();
  assert.equal(overlayHiddenAtDispatch, true, 'overlay must stay hidden while request-open is in flight');
  assert.equal(openRes.accepted, false);
  assert.equal(openRes.opened, false);
  assert.equal(page.overlay.hidden, true);
  assert.equal(page.w.document.body.classList.contains('react-chat-window-open'), false);
  assert.equal(page.openedCount, 0);
  assert.equal(page.galgameFetches, 0);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'idle', 'rejected initial open must not mark bootPhase ready before host ever shows window');
  assert.ok(!dispatchedCommands.some((cmd) => cmd.kind === 'get-snapshot'), 'pre-open eager snapshot satisfies B3 without redundant get-snapshot');

  // 4) Subsequent authoritative visible:true snapshot reconciles DOM, compactChatState, leases, and emits opened once.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 22,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: {
        owner: 'theater',
        leaseId: 'theater:1',
        priority: 80,
        desiredPresentation: 'expanded',
        desiredCompactState: 'input',
      },
      hostKind: 'pet',
    },
  }));
  await flush();
  assert.equal(page.overlay.hidden, false);
  assert.equal(page.w.document.body.classList.contains('react-chat-window-open'), true);
  assert.equal(page.shell.classList.contains('is-minimized'), false);
  assert.equal(page.props.chatSurfaceMode, 'compact');
  assert.equal(page.props.compactChatState, 'input');
  assert.equal(host.getShellState().compactChatState, 'input');
  assert.equal(machine.hasLease('theater'), true);
  assert.equal(page.openedCount, 1);
  assert.equal(page.galgameFetches, 1);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready', 'authoritative visible:true advances bootPhase to ready');

  // 5) Rapid consecutive snapshots (compact -> minimized -> compact -> hidden) while transitioning are never swallowed.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 23,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'minimized',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(page.shell.classList.contains('is-minimized'), true);
  assert.equal(page.props.chatSurfaceMode, 'minimized');
  assert.equal(machine.hasLease('theater'), false, 'stale lease cleared on new authoritative snapshot');

  // Immediately flip back to compact on the next tick (even while 400ms expand takeover timer would otherwise hold isMinimizeTransitioning).
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 24,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(page.shell.classList.contains('is-minimized'), false);
  assert.equal(page.props.chatSurfaceMode, 'compact');
  assert.equal(page.openedCount, 1, 'already-visible mode transitions must not re-fire opened');

  // Flip right back to minimized before compactExpandTimer (400ms) fires -> forceReconcile must not drop it!
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 25,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'minimized',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(page.shell.classList.contains('is-minimized'), true);
  assert.equal(page.props.chatSurfaceMode, 'minimized');

  // Finally hide-all again -> overlay hides cleanly.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 26,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'minimized',
      suppressions: ['hide-all'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(page.overlay.hidden, true);
  assert.equal(page.w.document.body.classList.contains('react-chat-window-open'), false);
});

test('closeWindow during booting or ready async open cancels stale continuation and protects subsequent launches', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  const host = page.w.reactChatWindowHost;

  // Case 1: closeWindow while bootPromise is pending -> stale gate resolves as cancelled, no zombie popup.
  const gate1 = deferred();
  page.parts.ensureBundleLoaded = () => gate1.promise;
  const p1 = host.openWindow({ source: 'user' });
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'booting');

  host.closeWindow();
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'idle');
  assert.equal(page.overlay.hidden, true);

  gate1.resolve();
  const r1 = await p1;
  await flush();
  assert.equal(r1.cancelled, true);
  assert.equal(r1.reason, 'stale-generation');
  assert.equal(page.overlay.hidden, true);
  assert.equal(page.openedCount, 0);

  // Case 2: openWindow (#2) -> closeWindow -> immediate openWindow (#3); stale #2 rejects/resolves without corrupting #3!
  const gate2 = deferred();
  const gate3 = deferred();
  let callIndex = 0;
  page.parts.ensureBundleLoaded = () => {
    callIndex += 1;
    return callIndex === 1 ? gate2.promise : gate3.promise;
  };
  const p2 = host.openWindow({ source: 'auto', auto: true });
  host.closeWindow();
  const p3 = host.openWindow({ source: 'theater', desiredCompactState: 'input' });

  // Stale #2 rejects BEFORE #3 resolves -> must NOT reset bootPhase or clear #3's pendingIntent/bootPromise!
  gate2.reject(new Error('stale bundle error'));
  const r2 = await p2;
  assert.equal(r2.cancelled, true);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'booting');
  assert.equal(host.getLaunchCoordinatorState().pendingIntent.source, 'theater');

  gate3.resolve();
  const r3 = await p3;
  await flush();
  assert.equal(r3.opened, true);
  assert.equal(page.overlay.hidden, false);
  assert.equal(page.props.compactChatState, 'input');
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');
  assert.equal(page.openedCount, 1);

  // Case 3: ready-state openWindow followed by same-tick closeWindow -> cancels cleanly, zero zombie reopen.
  const gate4 = deferred();
  page.parts.ensureBundleLoaded = () => gate4.promise;
  const p4 = host.openWindow({ source: 'user' });
  host.closeWindow();
  assert.equal(page.overlay.hidden, true);

  gate4.resolve();
  const r4 = await p4;
  await flush();
  assert.equal(r4.cancelled, true);
  assert.equal(r4.reason, 'stale-generation');
  assert.equal(page.overlay.hidden, true);
});

test('Web full -> minimized keeps surfaceMode full during 420ms animation, handles reverse queue, and resets on mid-collapse cancel', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'full' });
  const host = page.w.reactChatWindowHost;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  assert.equal(host.getChatSurfaceMode(), 'full');
  assert.equal(page.props.chatSurfaceMode, 'full');

  // Start Web full -> minimized collapse (420ms transition).
  host.setChatSurfaceMode('minimized');
  await page.clock.advance(100);
  assert.equal(page.parts.isMinimizeTransitioning, true);
  assert.equal(host.getChatSurfaceMode(), 'full', 'surfaceMode must stay full during collapse animation to prevent white flash');
  page.parts.renderWindow();
  assert.equal(page.props.chatSurfaceMode, 'full', 're-renders during collapse animation must keep full surface mounted');

  // Mid-collapse closeWindow cancels animation, keeps surfaceMode full, and resets shellMinimizedApplied so later collapse still works.
  host.closeWindow();
  assert.equal(page.parts.isMinimizeTransitioning, false);
  assert.equal(host.getChatSurfaceMode(), 'full');

  // Reopen and collapse again -> must actually run collapse animation and commit 'minimized' at 420ms.
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  host.setChatSurfaceMode('minimized');
  await page.clock.advance(100);
  assert.equal(page.parts.isMinimizeTransitioning, true);
  assert.equal(host.getChatSurfaceMode(), 'full');

  // Queue reverse expansion back to 'full' mid-collapse -> finishes collapse then flushes expansion to 'full'.
  host.setChatSurfaceMode('full');
  assert.equal(page.parts.pendingChatSurfaceMode.mode, 'full');
  await page.clock.advance(400);
  // Allow expand animation (420ms) to finish as well.
  await page.clock.advance(500);
  assert.equal(host.getChatSurfaceMode(), 'full');
  assert.equal(page.shell.classList.contains('is-minimized'), false);

  // Clean un-interrupted full -> minimized completes at 420ms.
  host.setChatSurfaceMode('minimized');
  await page.clock.advance(450);
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  assert.equal(host.getState().minimized, true);
  assert.equal(page.shell.classList.contains('is-minimized'), true);
});

test('game roundKey user override blocks same-round re-collapse (with or without roundKey), resets on new round, idle-dock carries owner, and subscribe notifies FIFO', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  const host = page.w.reactChatWindowHost;
  const machine = page.parts.shellStateMachine;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);

  // 1) Game round-1 acquires lease and minimizes; user manually expands -> same-round game collapses blocked (even without passing roundKey!).
  machine.acquireLease({ owner: 'game', roundKey: 'round-1', desiredPresentation: 'minimized' });
  assert.equal(host.setChatSurfaceMode('minimized', { owner: 'game', roundKey: 'round-1' }), 'minimized');
  await page.clock.advance(450);
  assert.equal(host.getChatSurfaceMode(), 'minimized');

  // User manually expands during round-1.
  assert.equal(host.setChatSurfaceMode('compact'), 'compact');
  await page.clock.advance(500);
  assert.equal(host.getShellState().userOverriddenGameRoundKey, 'round-1');

  // Same-round collapse WITH explicit roundKey is blocked.
  assert.equal(host.setChatSurfaceMode('minimized', { owner: 'game', roundKey: 'round-1' }), 'compact');
  // Same-round collapse WITHOUT explicit roundKey falls back to active game lease roundKey and is ALSO blocked!
  assert.equal(host.setChatSurfaceMode('minimized', { owner: 'game' }), 'compact');

  // New round-2 clears override and allows collapse again.
  machine.acquireLease({ owner: 'game', roundKey: 'round-2', desiredPresentation: 'minimized' });
  assert.equal(host.getShellState().userOverriddenGameRoundKey, null);
  assert.equal(host.setChatSurfaceMode('minimized', { owner: 'game', roundKey: 'round-2' }), 'minimized');
  await page.clock.advance(450);
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  machine.releaseLease('game');
  host.setChatSurfaceMode('compact');
  await page.clock.advance(500);

  // 2) enterIdleDock passes { owner: 'idle-dock' } so higher-priority theater lease blocks it both immediately and after queued transition flush.
  machine.acquireLease({ owner: 'theater', desiredPresentation: 'expanded' });
  page.parts.enterIdleDock();
  assert.equal(host.getChatSurfaceMode(), 'compact', 'theater lease (80) must block idle-dock (30)');
  machine.releaseLease('theater');

  // Also test queued-during-transition flush: enterIdleDock queued while expanding -> theater lease acquired before flush -> flush rejects idle-dock!
  host.setChatSurfaceMode('minimized', { skipShellCollapseAnimation: true });
  await page.clock.advance(50);
  host.setChatSurfaceMode('compact'); // enters 400ms expand takeover transition
  assert.equal(page.parts.isMinimizeTransitioning, true);
  page.parts.enterIdleDock();
  assert.equal(page.parts.pendingChatSurfaceMode.transitionOptions.owner, 'idle-dock');
  machine.acquireLease({ owner: 'theater', desiredPresentation: 'expanded' });
  await page.clock.advance(500);
  assert.equal(host.getChatSurfaceMode(), 'compact', 'queued idle-dock flush must be rejected once theater lease is active');
  machine.releaseLease('theater');

  // 3) Re-entrant subscriber transition delivers strictly FIFO to downstream subscribers.
  const downstreamEvents = [];
  let reentered = false;
  const unsubA = machine.subscribe((change) => {
    if (!reentered && change.mode === 'full') {
      reentered = true;
      machine.commitLocalSurfaceMode('compact', { source: 'reentrant-second' });
    }
  });
  const unsubB = machine.subscribe((change) => {
    downstreamEvents.push(`${change.previousMode}->${change.mode}`);
  });

  machine.commitLocalSurfaceMode('full', { source: 'reentrant-first' });
  unsubA();
  unsubB();
  assert.deepEqual(downstreamEvents, ['compact->full', 'full->compact']);
});

test('model-manager defer preserves theater desiredCompactState and deferred model reveal syncs visible + bootPhase', async (t) => {
  // 1) Model-manager hidden defers theater+input intent and merges lower-priority auto without losing desiredCompactState.
  const page1 = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  page1.w.document.body.classList.add('neko-main-ui-hidden-by-model-manager');

  const d1 = await page1.w.reactChatWindowHost.openWindow({ source: 'theater', desiredCompactState: 'input' });
  const d2 = await page1.w.reactChatWindowHost.openWindow({ auto: true, source: 'auto' });
  assert.equal(d1.deferred, 'model-manager-hidden');
  assert.equal(d2.deferred, 'model-manager-hidden');
  assert.equal(page1.w.reactChatWindowHost.getLaunchCoordinatorState().pendingDeferredIntent.source, 'theater');
  assert.equal(page1.w.reactChatWindowHost.getLaunchCoordinatorState().pendingDeferredIntent.desiredCompactState, 'input');
  assert.equal(page1.overlay.hidden, true);

  page1.w.document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
  page1.w.dispatchEvent(new page1.w.CustomEvent('neko:main-ui-hidden-by-model-manager-changed', {
    detail: { hidden: false },
  }));
  await flush();
  await page1.clock.advance(50);
  assert.equal(page1.overlay.hidden, false);
  assert.equal(page1.props.compactChatState, 'input');
  assert.equal(page1.w.reactChatWindowHost.getLaunchCoordinatorState().lastResolvedIntent.source, 'theater');

  // 2) Deferred model reveal updates visible + bootPhase so late auto is ignored.
  const page2 = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  page2.parts.shouldDelayCompactSurfaceOpenForModel = () => true;
  const deferRes = await page2.w.reactChatWindowHost.openWindow({ source: 'auto', auto: true });
  assert.equal(deferRes.deferred, 'model-pending');
  assert.equal(page2.overlay.hidden, true);
  assert.equal(page2.w.reactChatWindowHost.getShellState().visible, false);

  page2.parts.shouldDelayCompactSurfaceOpenForModel = () => false;
  page2.parts.revealPendingCompactSurfaceOpen();
  assert.equal(page2.overlay.hidden, false);
  assert.equal(page2.w.reactChatWindowHost.getShellState().visible, true);
  assert.equal(page2.w.reactChatWindowHost.getLaunchCoordinatorState().bootPhase, 'ready');

  const lateAuto = await page2.w.reactChatWindowHost.openWindow({ auto: true });
  assert.equal(lateAuto.ignored, true);
  assert.equal(lateAuto.reason, 'already-ready-auto');
});

test('authoritative visible:true snapshot before React bundle loads defers DOM reveal until mounted and respects intervening hide-all', async (t) => {
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => null,
      dispatchCommand: async () => ({ accepted: true }),
    },
  };
  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const realNekoChatWindow = page.w.NekoChatWindow;
  page.w.NekoChatWindow = null;
  const bundleGate = deferred();
  page.parts.ensureBundleLoaded = () => bundleGate.promise;

  // Proactive authoritative visible:true arrives while bundle is still loading -> must NOT reveal unmounted shell.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 30,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(page.overlay.hidden, true);
  assert.equal(page.openedCount, 0);

  // Bundle finishes loading -> reconciles latest authoritative state and reveals once.
  page.w.NekoChatWindow = realNekoChatWindow;
  bundleGate.resolve();
  await flush();
  assert.equal(page.overlay.hidden, false);
  assert.equal(page.openedCount, 1);
  assert.equal(page.galgameFetches, 1);
  assert.equal(page.props.chatSurfaceMode, 'compact');
});

test('proactive authoritative visible:true superseded by hide-all before bundle loads stays hidden with zero opened/galgame side effects', async (t) => {
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => null,
      dispatchCommand: async () => ({ accepted: true }),
    },
  };
  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const realNekoChatWindow = page.w.NekoChatWindow;
  page.w.NekoChatWindow = null;
  const bundleGate = deferred();
  page.parts.ensureBundleLoaded = () => bundleGate.promise;

  // seq=30 visible:true arrives while bundle is loading.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 30,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(page.overlay.hidden, true);
  assert.equal(page.openedCount, 0);

  // Higher-seq hide-all arrives BEFORE bundleGate resolves.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 31,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['hide-all'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));

  page.w.NekoChatWindow = realNekoChatWindow;
  bundleGate.resolve();
  await flush();
  assert.equal(page.overlay.hidden, true, 'must read latest hidden state instead of replaying stale visible snapshot');
  assert.equal(page.openedCount, 0);
  assert.equal(page.galgameFetches, 0);
});

test('separate Electron chat window starting with cached minimized snapshot initializes cleanly with openWindow/closeWindow bound', async (t) => {
  const cachedSnapshot = {
    protocolVersion: 1,
    seq: 5,
    reason: 'init',
    visible: true,
    renderActive: true,
    surfaceMode: 'compact',
    basePresentation: 'minimized',
    compactPresentation: 'minimized-external-ball',
    effectiveSurfaceMode: 'minimized',
    minimizedImplementation: 'external-ball-opacity-carrier',
    suppressions: [],
    ownerLease: null,
    hostKind: 'standalone',
  };
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => cachedSnapshot,
      dispatchCommand: async () => ({ accepted: true }),
    },
  };

  // Must not throw before I.syncChatSurfaceModeUI / I.openWindow / I.closeWindow are assigned.
  const page = await createHostPage(t, { sameWindow: false, desktopHost });
  const host = page.w.reactChatWindowHost;
  assert.equal(typeof host.openWindow, 'function');
  assert.equal(typeof host.closeWindow, 'function');
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  assert.equal(host.getState().minimized, true);
  assert.equal(host.getShellState().lastSnapshotSeq, 5);
  assert.equal(page.overlay.hidden, false);
});

test('authoritative closeWindow while request-open is in flight dispatches ordered request-close and converges hidden', async (t) => {
  const dispatchedCommands = [];
  const openGate = deferred();
  const closeGate = deferred();
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 39,
        visible: false,
        renderActive: false,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        dispatchedCommands.push(command);
        if (command.kind === 'request-open') return openGate.promise;
        if (command.kind === 'request-close') return closeGate.promise;
        return Promise.resolve({ accepted: true });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;

  const openPromise = host.openWindow({ source: 'user' });
  await flush();
  const openCmd = dispatchedCommands.find((cmd) => cmd.kind === 'request-open');
  assert.ok(openCmd, 'request-open must be dispatched');

  // Close while request-open is still in flight -> must dispatch ordered request-close.
  host.closeWindow();
  const closeCmd = dispatchedCommands.find((cmd) => cmd.kind === 'request-close');
  assert.ok(closeCmd, 'request-close must be dispatched to authoritative host');
  assert.equal(closeCmd.reason, 'user');
  assert.ok(closeCmd.clientSeq > openCmd.clientSeq, 'request-close clientSeq must be ordered after request-open');

  // Host resolves request-open (seq=40, visible:true), followed by ordered request-close (seq=41, visible:false).
  openGate.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 40,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  const openResult = await openPromise;
  assert.equal(openResult.opened, false, 'superseded request-open must not report opened:true after closeWindow');
  assert.equal(openResult.cancelled, true);
  assert.equal(openResult.reason, 'stale-generation');
  closeGate.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 41,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  await flush();

  assert.equal(page.overlay.hidden, true);
  assert.equal(host.getShellState().visible, false);
  assert.equal(host.getShellState().lastSnapshotSeq, 41);
  assert.deepEqual(host.getShellState().suppressions, ['user-closed']);
});

test('Web folded ball opened via theater setViewProps + openWindow unfolds shell and keeps input state', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  const host = page.w.reactChatWindowHost;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);

  // Fold chat to ball on Web homepage.
  host.setChatSurfaceMode('minimized');
  await page.clock.advance(1000);
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  assert.equal(page.shell.classList.contains('is-minimized'), true);

  // Theater starts (app-theater-runtime.js:747-759): setViewProps({chatSurfaceMode:'compact', compactChatState:'input'}) then openWindow().
  const theaterProps = {
    theaterPresentation: { active: true, phase: 'performing', history: [], suggestedInputs: [] },
    chatSurfaceMode: 'compact',
    compactChatState: 'input',
  };
  host.setViewProps(theaterProps);
  // Before openWindow(), shell is still a ball so logical surfaceMode stays minimized (no shell/state split).
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  assert.equal(page.shell.classList.contains('is-minimized'), true);

  await host.openWindow();
  await page.clock.advance(1000);
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(page.shell.classList.contains('is-minimized'), false, 'Web shell must unfold out of is-minimized');
  assert.equal(host.getState().minimized, false);
  assert.equal(page.props.compactChatState, 'input');

  // If user folds back to ball while theater ticks setViewProps every character, clicking ball (toggleMinimized) still unfolds cleanly.
  host.setChatSurfaceMode('minimized');
  await page.clock.advance(1000);
  host.setViewProps(theaterProps);
  host.setViewProps(theaterProps);
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  assert.equal(page.shell.classList.contains('is-minimized'), true);
  assert.equal(page.parts.toggleMinimized(), true);
  await page.clock.advance(1000);
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(page.shell.classList.contains('is-minimized'), false);
});

test('idle-dock 460ms fallback executes queued pending minimize side effects and reverts shell if higher-priority lease blocks it', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  const host = page.w.reactChatWindowHost;
  const I = page.parts;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);

  // Case 1: expand animation stalled past 460ms while idle-dock queued pendingChatSurfaceMode={mode:'minimized'}.
  I.isMinimizeTransitioning = true;
  I.idleDockTier = I.IDLE_DOCK_TIER_CAT2;
  page.modes.length = 0;
  I.enterIdleDock();
  assert.equal(I.pendingChatSurfaceMode.mode, 'minimized');
  assert.equal(I.pendingChatSurfaceMode.transitionOptions.owner, 'idle-dock');

  // 460ms fallback fires directly while pendingChatSurfaceMode is still queued -> must run full setChatSurfaceMode side effects!
  await page.clock.advance(470);
  assert.equal(host.getChatSurfaceMode(), 'minimized');
  assert.equal(page.props.chatSurfaceMode, 'minimized');
  assert.ok(page.modes.includes('minimized'), 'chat-surface-mode-change event must be emitted');
  assert.equal(I.lastRestorableChatSurfaceMode, 'compact');
  assert.equal(page.shell.classList.contains('is-minimized'), true);

  // Case 2: if theater lease activates before the 460ms fallback flushes the queued idle-dock minimize,
  // fallback must reject and revert .is-minimized instead of leaving shell split as a ball.
  I.idleDockActive = false;
  I.idleDockTriggeredMinimize = false;
  I.idleDockTier = I.IDLE_DOCK_TIER_NONE;
  host.setChatSurfaceMode('compact');
  await page.clock.advance(500);
  I.isMinimizeTransitioning = true;
  I.idleDockTier = I.IDLE_DOCK_TIER_CAT2;
  I.enterIdleDock();
  I.shellStateMachine.acquireLease({ owner: 'theater', desiredPresentation: 'expanded' });
  await page.clock.advance(470);
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(page.shell.classList.contains('is-minimized'), false, 'rejected idle-dock fallback must not leave shell stuck minimized');
  I.shellStateMachine.releaseLease('theater');
});

test('authoritative snapshot hostSession/epoch change resets seq monotonicity and pre-first-frame /chat_full preserves initial mode', async (t) => {
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => null,
      dispatchCommand: async () => ({ accepted: true }),
    },
  };
  const page = await createHostPage(t, { sameWindow: false, dataInitialMode: 'full', desktopHost });
  const host = page.w.reactChatWindowHost;
  const machine = page.parts.shellStateMachine;

  // Before first snapshot arrives (lastSnapshotSeq === -1), pre-snapshot bootstrap default seeds /chat_full as 'full'.
  assert.equal(host.getShellState().lastSnapshotSeq, -1);
  const initRes = machine.applyInitialSurfaceMode('full');
  assert.equal(initRes.preSnapshotDefault, true);
  assert.equal(host.getChatSurfaceMode(), 'full');
  assert.equal(host.getShellState().lastRestorableSurfaceMode, 'full');

  // First authoritative snapshot from epoch-1 arrives with seq=50.
  const s1 = host.applyAuthoritativeSurfaceSnapshot({
    protocolVersion: 1,
    hostSession: 'host-epoch-1',
    seq: 50,
    visible: true,
    renderActive: true,
    surfaceMode: 'full',
    effectiveSurfaceMode: 'full',
    suppressions: [],
    hostKind: 'standalone',
  });
  assert.equal(s1.applied, true);
  assert.equal(host.getShellState().lastSnapshotEpoch, 'host-epoch-1');
  assert.equal(host.getShellState().lastSnapshotSeq, 50);

  // Same epoch with lower seq is still rejected as stale.
  const stale = host.applyAuthoritativeSurfaceSnapshot({
    protocolVersion: 1,
    hostSession: 'host-epoch-1',
    seq: 1,
    visible: true,
    surfaceMode: 'compact',
    effectiveSurfaceMode: 'compact',
    suppressions: [],
  });
  assert.equal(stale.applied, false);
  assert.equal(stale.reason, 'stale-seq');

  // Main-process controller restart with new hostSession epoch-2 and seq=1 resets monotonicity and converges!
  const reset = host.applyAuthoritativeSurfaceSnapshot({
    protocolVersion: 1,
    hostSession: 'host-epoch-2',
    seq: 1,
    visible: true,
    renderActive: true,
    surfaceMode: 'compact',
    effectiveSurfaceMode: 'compact',
    suppressions: [],
    hostKind: 'standalone',
  });
  assert.equal(reset.applied, true);
  assert.equal(host.getShellState().lastSnapshotEpoch, 'host-epoch-2');
  assert.equal(host.getShellState().lastSnapshotSeq, 1);
  assert.equal(host.getChatSurfaceMode(), 'compact');

  // Delayed in-flight response from retired host-epoch-1 (even with higher seq=51) must be rejected as stale-epoch!
  const retiredBounce = host.applyAuthoritativeSurfaceSnapshot({
    protocolVersion: 1,
    hostSession: 'host-epoch-1',
    seq: 51,
    visible: false,
    renderActive: false,
    surfaceMode: 'full',
    effectiveSurfaceMode: 'full',
    suppressions: ['hide-all'],
    hostKind: 'standalone',
  });
  assert.equal(retiredBounce.applied, false);
  assert.equal(retiredBounce.reason, 'stale-epoch');
  assert.equal(host.getShellState().lastSnapshotEpoch, 'host-epoch-2');
  assert.equal(host.getShellState().lastSnapshotSeq, 1);
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(host.getShellState().visible, true);
});

test('deferred explicit open under model-manager hidden is not dropped by a subsequent late auto open', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  const host = page.w.reactChatWindowHost;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  host.closeWindow();
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');
  assert.equal(page.overlay.hidden, true);

  // Model manager hides main UI; theater tries to open with input state -> deferred.
  page.w.document.body.classList.add('neko-main-ui-hidden-by-model-manager');
  const deferredRes = await host.openWindow({ source: 'theater', desiredCompactState: 'input' });
  assert.equal(deferredRes.deferred, 'model-manager-hidden');
  assert.equal(host.getLaunchCoordinatorState().pendingDeferredIntent.source, 'theater');

  // Model manager unhides; before the hidden-changed event runs, a late auto open arrives first.
  page.w.document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
  const resumed = await host.openWindow({ auto: true, source: 'auto' });
  await page.clock.advance(50);
  assert.equal(resumed.opened, true, 'merged deferred theater open must execute instead of being dropped by auto');
  assert.equal(page.overlay.hidden, false);
  assert.equal(page.props.compactChatState, 'input');
  assert.equal(host.getLaunchCoordinatorState().pendingDeferredIntent, null);
});

for (const mode of ['compact', 'full']) {
  test(`GalGame reuses pending and completed options across F8 and minimization (${mode})`, async (t) => {
    const requests = [];
    const page = await createHostPage(t, {
      sameWindow: mode === 'compact', dataInitialMode: mode,
      desktopHost: { chatSurface: { supportsSurfaceSnapshot: true, dispatchCommand: () => ({ accepted: true }) } },
      galgameFetch(url, init) {
        assert.equal(url, '/api/galgame/options');
        const response = deferred();
        requests.push({ ...response, signal: init.signal, payload: JSON.parse(init.body) });
        return response.promise;
      },
    });
    const host = page.w.reactChatWindowHost;
    let seq = 0;
    async function show(visible, effectiveSurfaceMode = mode) {
      page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
        detail: {
          protocolVersion: 1, seq: ++seq, surfaceMode: mode, effectiveSurfaceMode,
          visible, renderActive: visible, suppressions: visible ? [] : ['hide-all'],
        },
      }));
      await flush();
      assert.equal(page.overlay.hidden, !visible);
      assert.equal(host.getChatSurfaceMode(), effectiveSurfaceMode);
    }
    const reply = text => ({ ok: true, json: async () => ({ options: [{ label: 'A', text }] }) });
    await show(false);
    host.setMessages([{ id: 'a1', role: 'assistant', blocks: [{ type: 'text', text: 'Hello' }] }]);
    await show(true);
    assert.equal(requests.length, 1);
    for (let i = 0; i < 12; i++) {
      await show(false);
      await show(true);
    }
    assert.equal(requests.length, 1, 'F8 must not restart the pending request');
    assert.equal(requests[0].signal.aborted, false);
    await show(false);
    requests[0].resolve(reply('First choice'));
    await flush();
    await show(true);
    if (mode === 'compact') {
      await show(true, 'minimized');
      await show(false, 'minimized');
      await show(true, 'minimized');
      await show(true);
    }
    assert.equal(requests.length, 1, 'the completed choices survive a temporary hide');
    assert.equal(page.parts.state.galgameOptions[0].text, 'First choice');

    // A proactive turn can arrive while hidden without an intervening user message.
    await show(false);
    host.appendMessage({ id: 'a2', role: 'assistant', blocks: [{ type: 'text', text: 'New reply' }] });
    assert.equal(requests.length, 1);
    await show(true);
    assert.equal(requests.length, 2);
    assert.equal(requests[1].payload.messages.at(-1).text, 'New reply');
    requests[1].resolve(reply('Second choice'));
    await flush();
    assert.equal(page.parts.state.galgameOptions[0].text, 'Second choice');
    host.refreshGalgameOptions();
    assert.equal(requests.length, 3, 'explicit refresh remains available');
    host.setGalgameModeEnabled(false, { persist: false });
    assert.equal(requests[2].signal.aborted, true);
  });
}

test('GalGame retries empty or failed requests and refreshes when the same bubble changes', async (t) => {
  const requests = [];
  const page = await createHostPage(t, {
    web: true, sameWindow: false,
    galgameFetch: async (_url, init) => {
      requests.push(JSON.parse(init.body));
      if (requests.length === 1) return { ok: false, status: 503 };
      if (requests.length === 2) return { ok: true, json: async () => ({ options: [] }) };
      if (requests.length === 3) {
        const options = ['A', 'B', 'C'].map(label => ({ label, text: 'Fallback ' + label }));
        return { ok: true, status: 200, json: async () => ({ success: true, fallback: true, options }) };
      }
      const options = [{ label: 'A', text: 'Choice' }];
      return { ok: true, json: async () => ({ options }) };
    },
  });
  const host = page.w.reactChatWindowHost;
  host.setMessages([{ id: 'a1', role: 'assistant', blocks: [{ type: 'text', text: 'Hello' }] }]);
  await host.openWindow({ source: 'user' });
  await flush();
  assert.equal(requests.length, 1);
  const restore = async () => {
    page.parts.refetchGalgameOptionsAfterOpen();
    await flush();
  };
  await restore();
  await restore();
  assert.equal(requests.length, 3);
  assert.equal(page.parts.state.galgameOptions[0].text, 'Fallback A');
  await restore();
  assert.equal(requests.length, 4, 'restore retries a 200 response with fallback options');
  assert.equal(page.parts.state.galgameOptions[0].text, 'Choice');
  await restore();
  assert.equal(requests.length, 4, 'restore reuses the successful retry');
  host.updateMessage('a1', { blocks: [{ type: 'text', text: 'Edited' }] });
  await restore();
  assert.equal(requests.at(-1).messages.at(-1).text, 'Edited');
  page.w.getCurrentLocale = () => 'ja';
  await restore();
  assert.equal(requests.at(-1).language, 'ja');
  page.w.appState.lanlan_name = 'Another';
  await restore();
  assert.equal(requests.at(-1).lanlan_name, 'Another');
  host.closeWindow();
  await host.openWindow({ source: 'user' });
  await flush();
  assert.equal(requests.length, 8, 'explicit close invalidates the previous choices');
});

test('authoritative visible:true -> false snapshot runs full local close teardown without echoing request-close', async (t) => {
  const dispatchedCommands = [];
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        hostSession: 'host-s1',
        seq: 10,
        visible: true,
        renderActive: true,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: { owner: 'theater', desiredPresentation: 'expanded', desiredCompactState: 'input' },
        hostKind: 'pet',
      }),
      dispatchCommand: async (command) => {
        dispatchedCommands.push(command);
        return { accepted: true };
      },
    },
  };
  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;
  let closedEvents = 0;
  page.w.addEventListener('react-chat-window:closed', () => {
    closedEvents += 1;
  });

  assert.equal(page.overlay.hidden, false);
  assert.equal(host.getShellState().compactChatState, 'input');
  const genBefore = host.getLaunchCoordinatorState().launchGeneration;
  const galgameSeqBefore = page.parts.state._galgameRequestSeq;
  const cancelSeqBefore = page.parts.compactMinimizeCancelSeq;

  // 1) Temporary suppression (e.g. screenshot hide-all / drawing-guess): hides overlay WITHOUT tearing down
  //    voice recording, compact input state, or launchGeneration!
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      hostSession: 'host-s1',
      seq: 11,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['hide-all'],
      ownerLease: { owner: 'theater', desiredPresentation: 'expanded', desiredCompactState: 'input' },
      hostKind: 'pet',
    },
  }));
  assert.equal(page.overlay.hidden, true);
  assert.equal(closedEvents, 0, 'temporary hide-all suppression must NOT emit close teardown');
  assert.equal(host.getLaunchCoordinatorState().launchGeneration, genBefore);
  assert.equal(host.getShellState().compactChatState, 'input');

  // 2) While STILL hidden under temporary hide-all (NO intermediate visible:true!), user closes chat
  //    -> next snapshot adds 'user-closed' -> owed close teardown MUST execute exactly once!
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      hostSession: 'host-s1',
      seq: 12,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['hide-all', 'user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));

  assert.equal(page.overlay.hidden, true);
  assert.equal(page.w.document.body.classList.contains('react-chat-window-open'), false);
  assert.equal(closedEvents, 1, 'owed close teardown must fire when hide-all transitions directly to user-closed without intermediate visible:true');
  assert.equal(host.getLaunchCoordinatorState().launchGeneration, genBefore + 1);
  assert.ok(page.parts.state._galgameRequestSeq > galgameSeqBefore, 'in-flight galgame request must be invalidated');
  assert.equal(page.parts.compactMinimizeCancelSeq, cancelSeqBefore + 1);
  assert.equal(host.getShellState().compactChatState, 'default');

  // 3) Redundant subsequent hidden user-closed snapshot must NOT fire close teardown a second time.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      hostSession: 'host-s1',
      seq: 13,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(closedEvents, 1, 'close teardown must run strictly once');
  assert.equal(
    dispatchedCommands.filter((cmd) => cmd.kind === 'request-close').length,
    0,
    'authoritative host hide must not echo a duplicate request-close back to main process'
  );
});

test('cached authoritative visible:true snapshot waits for storage startup barrier before mounting, and epoch-less -> epoch transition resets seq', async (t) => {
  const barrier = deferred();
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 10,
        visible: true,
        renderActive: true,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: async () => ({ accepted: true }),
    },
  };
  const page = await createHostPage(t, { sameWindow: true, desktopHost, barrier: barrier.promise });
  const host = page.w.reactChatWindowHost;

  // Storage barrier is still pending -> state machine already converged seq=10,
  // but React must NOT mount or reveal overlay before initAfterStorageBarrier() finishes!
  assert.equal(host.getShellState().lastSnapshotSeq, 10);
  assert.equal(page.log.filter((entry) => entry === 'mount').length, 0);
  assert.equal(page.overlay.hidden, true);

  // Resolve storage barrier -> init() restores font/tutorial locks/viewProps, then flushes authoritative DOM reconcile.
  barrier.resolve();
  await flush();
  assert.equal(page.parts.mounted, true);
  assert.ok(page.log.includes('mount'));
  assert.equal(page.overlay.hidden, false);
  assert.equal(page.openedCount, 1);

  // Transition from epoch-less startup snapshot (seq=10) to first hostSession epoch (seq=1) is accepted!
  const epochInit = host.applyAuthoritativeSurfaceSnapshot({
    protocolVersion: 1,
    hostSession: 'epoch-1',
    seq: 1,
    visible: true,
    renderActive: true,
    surfaceMode: 'compact',
    effectiveSurfaceMode: 'minimized',
    suppressions: [],
    ownerLease: null,
    hostKind: 'pet',
  });
  assert.equal(epochInit.applied, true);
  assert.equal(host.getShellState().lastSnapshotEpoch, 'epoch-1');
  assert.equal(host.getShellState().lastSnapshotSeq, 1);
  assert.equal(host.getChatSurfaceMode(), 'minimized');

  // Once an epoch is established, a late epoch-less snapshot (even with higher seq=15) must be rejected as stale-epoch!
  const lateEpochless = host.applyAuthoritativeSurfaceSnapshot({
    protocolVersion: 1,
    seq: 15,
    visible: true,
    renderActive: true,
    surfaceMode: 'compact',
    effectiveSurfaceMode: 'compact',
    suppressions: [],
  });
  assert.equal(lateEpochless.applied, false);
  assert.equal(lateEpochless.reason, 'stale-epoch');
  assert.equal(host.getShellState().lastSnapshotSeq, 1);
  assert.equal(host.getChatSurfaceMode(), 'minimized');
});

test('authoritative openWindow reads applied visibility for flat hidden replies, stale wrapped replies, and non-auto requireExpanded:false', async (t) => {
  let replyMode = 'flat-hidden';
  let pageRef = null;
  const dispatchedCommands = [];
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 5,
        visible: false,
        renderActive: false,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: async (command) => {
        dispatchedCommands.push(command);
        if (command.kind !== 'request-open') return { accepted: true };
        if (replyMode === 'flat-hidden') {
          return {
            protocolVersion: 1,
            seq: 7,
            visible: false,
            renderActive: false,
            surfaceMode: 'compact',
            effectiveSurfaceMode: 'compact',
            suppressions: ['hide-all'],
            ownerLease: null,
            hostKind: 'pet',
          };
        }
        if (replyMode === 'stale-wrapped-after-hide') {
          pageRef.w.dispatchEvent(new pageRef.w.CustomEvent('neko:chat-surface-state-snapshot', {
            detail: {
              protocolVersion: 1,
              seq: 12,
              visible: false,
              renderActive: false,
              surfaceMode: 'compact',
              effectiveSurfaceMode: 'compact',
              suppressions: ['hide-all'],
              ownerLease: null,
              hostKind: 'pet',
            },
          }));
          return {
            accepted: true,
            snapshot: {
              protocolVersion: 1,
              seq: 11,
              visible: true,
              renderActive: true,
              surfaceMode: 'compact',
              effectiveSurfaceMode: 'compact',
              suppressions: [],
              ownerLease: null,
              hostKind: 'pet',
            },
          };
        }
        return {
          accepted: true,
          snapshot: {
            protocolVersion: 1,
            seq: 20,
            visible: true,
            renderActive: true,
            surfaceMode: 'compact',
            effectiveSurfaceMode: 'compact',
            suppressions: [],
            ownerLease: null,
            hostKind: 'pet',
          },
        };
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  pageRef = page;
  const host = page.w.reactChatWindowHost;

  // 1) Flat hidden reply: opened must be false and bootPhase must remain idle so a subsequent auto retry is not blocked.
  const flatRes = await host.openWindow({ source: 'auto' });
  assert.equal(flatRes.opened, false);
  assert.equal(host.getShellState().lastSnapshotSeq, 7, 'flat hidden reply seq=7 must be applied to state machine');
  assert.equal(page.overlay.hidden, true);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'idle');

  // 2) Stale wrapped visible reply after newer seq=12 hidden push: opened must still be false.
  replyMode = 'stale-wrapped-after-hide';
  const staleRes = await host.openWindow({ source: 'auto' });
  assert.equal(staleRes.opened, false);
  assert.equal(page.overlay.hidden, true);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'idle');

  // 3) Host confirms visible:true -> opened:true and bootPhase advances to ready.
  replyMode = 'visible';
  const okRes = await host.openWindow({ source: 'user' });
  assert.equal(okRes.opened, true);
  assert.equal(page.overlay.hidden, false);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');

  // 4) Once ready, late source:'auto' is ignored, but non-auto source with requireExpanded:false still dispatches!
  const lateAuto = await host.openWindow({ source: 'auto' });
  assert.equal(lateAuto.ignored, true);
  assert.equal(lateAuto.reason, 'already-ready-auto');

  const openCountBefore = dispatchedCommands.filter((c) => c.kind === 'request-open').length;
  const theaterPassive = await host.openWindow({ source: 'theater', requireExpanded: false });
  assert.equal(theaterPassive.ignored, undefined);
  assert.equal(theaterPassive.opened, true);
  assert.equal(dispatchedCommands.filter((c) => c.kind === 'request-open').length, openCountBefore + 1);
  assert.equal(dispatchedCommands.at(-1).source, 'theater');
  assert.equal(dispatchedCommands.at(-1).requireExpanded, false);
});

test('authoritative closeWindow waits for host visible:false confirmation before hiding or dispatching closed event', async (t) => {
  let closeReject = true;
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: true,
        renderActive: true,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: async (command) => {
        if (command.kind === 'request-close') {
          if (closeReject) {
            return {
              accepted: false,
              reason: 'audio-recording',
              snapshot: {
                protocolVersion: 1,
                seq: 2,
                visible: true,
                renderActive: true,
                surfaceMode: 'compact',
                effectiveSurfaceMode: 'compact',
                suppressions: [],
                ownerLease: null,
                hostKind: 'pet',
              },
            };
          }
          return {
            accepted: true,
            snapshot: {
              protocolVersion: 1,
              seq: 3,
              visible: false,
              renderActive: false,
              surfaceMode: 'compact',
              effectiveSurfaceMode: 'compact',
              suppressions: ['user-closed'],
              ownerLease: null,
              hostKind: 'pet',
            },
          };
        }
        return { accepted: true };
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;
  let closedEvents = 0;
  page.w.addEventListener('react-chat-window:closed', () => { closedEvents += 1; });

  assert.equal(page.overlay.hidden, false);
  // 1) Rejected request-close must NOT hide overlay or fire irreversible react-chat-window:closed.
  host.closeWindow();
  assert.equal(page.overlay.hidden, false, 'must not optimistically hide before host confirms');
  assert.equal(closedEvents, 0, 'must not optimistically dispatch closed before host confirms');
  await flush();
  assert.equal(page.overlay.hidden, false);
  assert.equal(closedEvents, 0);

  // 2) Confirmed request-close (visible:false + user-closed) runs teardown once.
  closeReject = false;
  host.closeWindow();
  assert.equal(page.overlay.hidden, false, 'still waits for host response');
  assert.equal(closedEvents, 0);
  await flush();
  assert.equal(page.overlay.hidden, true);
  assert.equal(closedEvents, 1);
});

test('Web full collapse mid-flight interrupted by theater setViewProps + openWindow cancels stale timer and keeps compact/input', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'full' });
  const host = page.w.reactChatWindowHost;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  assert.equal(host.getChatSurfaceMode(), 'full');

  // Begin full -> minimized collapse animation (420ms fallback timer pending).
  host.setChatSurfaceMode('minimized');
  assert.equal(page.parts.isMinimizeTransitioning, true);
  assert.equal(page.shell.classList.contains('is-collapsing'), true);
  assert.equal(page.shell.classList.contains('is-minimized'), false);

  // Within 420ms, theater switches to compact/input and calls openWindow().
  host.setViewProps({
    theaterPresentation: { active: true, phase: 'performing', history: [], suggestedInputs: [] },
    chatSurfaceMode: 'compact',
    compactChatState: 'input',
  });
  const openRes = await host.openWindow();
  assert.equal(openRes.opened, true);
  assert.equal(page.parts.isMinimizeTransitioning, false);
  assert.equal(page.shell.classList.contains('is-collapsing'), false);
  assert.equal(page.shell.classList.contains('is-minimized'), false);
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(page.props.compactChatState, 'input');

  // Advance past the old 420ms collapse timer -> must NOT re-collapse or wipe theater input state.
  await page.clock.advance(1000);
  assert.equal(page.shell.classList.contains('is-minimized'), false, 'cancelled collapse timer must not fire');
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(host.getState().minimized, false);
  assert.equal(page.props.compactChatState, 'input');
});

test('ensureBundleLoaded marks script dataset.error when onload runs without NekoChatWindow API so retry recreates script', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false });
  const realNekoChatWindow = page.w.NekoChatWindow;
  page.w.NekoChatWindow = null;

  // First load fires onload with missing API -> must reject AND set dataset.error = 'true'.
  const firstPromise = page.parts.ensureBundleLoaded();
  const firstScript = page.w.document.querySelector('script[data-react-chat-window-bundle="true"]');
  assert.ok(firstScript);
  firstScript.onload();
  await assert.rejects(firstPromise, /API is missing/);
  assert.equal(firstScript.dataset.error, 'true');

  // Second call removes stale error script, appends fresh script, and resolves once API exists.
  const secondPromise = page.parts.ensureBundleLoaded();
  const secondScript = page.w.document.querySelector('script[data-react-chat-window-bundle="true"]');
  assert.ok(secondScript);
  assert.notEqual(secondScript, firstScript, 'stale broken script must be replaced on retry');
  page.w.NekoChatWindow = realNekoChatWindow;
  secondScript.onload();
  const loadedApi = await secondPromise;
  assert.equal(loadedApi, realNekoChatWindow);
});

test('authoritative closeWindow immediately followed by openWindow is not killed by close confirmation teardown (1A-i & 1A-ii)', async (t) => {
  const dispatchedCommands = [];
  const closeGate1 = deferred();
  const closeGate2 = deferred();
  const openGate2 = deferred();
  let closeCalls = 0;
  let openCalls = 0;

  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: true,
        renderActive: true,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        dispatchedCommands.push(command);
        if (command.kind === 'request-close') {
          closeCalls += 1;
          return closeCalls === 1 ? closeGate1.promise : closeGate2.promise;
        }
        if (command.kind === 'request-open') {
          openCalls += 1;
          if (openCalls === 1) {
            return Promise.resolve({
              accepted: true,
              snapshot: {
                protocolVersion: 1,
                seq: 3,
                visible: true,
                renderActive: true,
                surfaceMode: 'compact',
                effectiveSurfaceMode: 'compact',
                suppressions: [],
                ownerLease: null,
                hostKind: 'pet',
              },
            });
          }
          return openGate2.promise;
        }
        return Promise.resolve({ accepted: true });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;
  assert.equal(page.overlay.hidden, false);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');

  // 1A-i: closeWindow() immediately followed by openWindow(), with request-close confirmation arriving
  // BEFORE openWindow's ensureBundleLoaded().then microtask runs.
  const bundleGate = deferred();
  const origEnsureBundle = page.parts.ensureBundleLoaded;
  page.parts.ensureBundleLoaded = () => bundleGate.promise;

  host.closeWindow();
  const reopenPromise1 = host.openWindow({ source: 'user' });

  // Close confirmation arrives while reopen #1 is still before request-open dispatch.
  closeGate1.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 2,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  await flush();
  assert.equal(page.overlay.hidden, true);

  // Release reopen #1 -> MUST still dispatch request-open and open cleanly (not cancelled by close teardown!).
  bundleGate.resolve();
  const reopenRes1 = await reopenPromise1;
  assert.equal(reopenRes1.opened, true, '1A-i: reopen after closeWindow must not be swallowed');
  assert.equal(reopenRes1.cancelled, undefined);
  assert.equal(page.overlay.hidden, false);
  assert.equal(openCalls, 1);

  // 1A-ii: closeWindow() -> openWindow() dispatches request-open #2 -> host confirms close #2 (visible:false)
  // THEN confirms open #2 (visible:true). Open #2 MUST resolve opened:true (not stale-generation).
  page.parts.ensureBundleLoaded = origEnsureBundle;
  host.closeWindow();
  const reopenPromise2 = host.openWindow({ source: 'user' });
  await flush();
  assert.equal(openCalls, 2);

  closeGate2.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 4,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  await flush();
  assert.equal(page.overlay.hidden, true);

  openGate2.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 5,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  const reopenRes2 = await reopenPromise2;
  assert.equal(reopenRes2.opened, true, '1A-ii: open #2 after close #2 must resolve opened:true');
  assert.equal(reopenRes2.cancelled, undefined);
  assert.equal(page.overlay.hidden, false);
});

test('rejected local request-close clears pending close token so a later unsolicited host hide still cancels in-flight open', async (t) => {
  const openGate = deferred();
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: true,
        renderActive: true,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        if (command.kind === 'request-close') {
          return Promise.resolve({
            accepted: false,
            reason: 'audio-recording',
            snapshot: {
              protocolVersion: 1,
              seq: 2,
              visible: true,
              renderActive: true,
              surfaceMode: 'compact',
              effectiveSurfaceMode: 'compact',
              suppressions: [],
              ownerLease: null,
              hostKind: 'pet',
            },
          });
        }
        if (command.kind === 'request-open') return openGate.promise;
        return Promise.resolve({ accepted: true });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;

  // Local close rejected -> token MUST be cleaned up.
  host.closeWindow();
  await flush();
  assert.equal(page.overlay.hidden, false);

  // Later openWindow is in flight when an UNSOLICITED host close arrives -> must cancel in-flight open!
  const pendingOpen = host.openWindow({ source: 'user' });
  await flush();
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 3,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  openGate.resolve({ accepted: true });
  const res = await pendingOpen;
  assert.equal(res.opened, false);
  assert.equal(res.cancelled, true);
  assert.equal(res.reason, 'stale-generation');
});

async function createTutorialLaunch(t, snapshot = {}, firstOpen) {
  const opens = [];
  const bundle = deferred();
  const chatSurface = {
    getLatestSnapshot: () => ({
      protocolVersion: 1, seq: 1, visible: false, surfaceMode: 'compact',
      suppressions: [], ownerLease: null, ...snapshot,
    }),
    dispatchCommand(command) {
      if (command.kind === 'request-open') {
        opens.push(command);
        if (firstOpen && opens.length === 1) return firstOpen.promise;
      }
      return { accepted: true };
    },
  };
  const page = await createHostPage(t, { desktopHost: { chatSurface } });
  page.parts.ensureBundleLoaded = () => bundle.promise;
  return { host: page.w.reactChatWindowHost, opens, bundle };
}

test('an unleased tutorial hint cannot revive a cancelled prepare during cold boot', async (t) => {
  const { host, opens, bundle } = await createTutorialLaunch(t);
  const tutorialLease = { leaseId: 'tutorial:prepare', cancelled: false };
  const pending = host.openWindow({ source: 'tutorial', tutorialLease });
  assert.equal(host.openWindow({ source: 'tutorial' }), pending);
  tutorialLease.cancelled = true;
  bundle.resolve();
  assert.equal((await pending).cancelled, true);
  assert.deepEqual(opens, []);
});

test('a new tutorial lease supersedes an earlier cancellation without leaking local guards to IPC', async (t) => {
  const { host, opens, bundle } = await createTutorialLaunch(t, {
    ownerLease: { owner: 'tutorial', leaseId: 'tutorial:next', desiredPresentation: 'expanded' },
  });
  const pending = host.openWindow({ source: 'tutorial', tutorialLease: { leaseId: 'tutorial:old', cancelled: true } });
  const next = { leaseId: 'tutorial:next', cancelled: false };
  host.openWindow({ source: 'tutorial', tutorialLease: next });
  host.openWindow({ source: 'tutorial' });
  bundle.resolve();
  assert.equal((await pending).intent.tutorialLease, next);
  assert.deepEqual(opens.map(cmd => cmd.source), ['tutorial']);
  assert.ok(!('tutorialLease' in opens[0]));
});

test('cancelling a queued tutorial preserves unsent audio without replaying the theater request in flight', async (t) => {
  const theater = deferred();
  const { host, opens, bundle } = await createTutorialLaunch(t, {}, theater);
  const pending = host.openWindow({ source: 'theater', desiredCompactState: 'input' });
  bundle.resolve();
  await flush();
  assert.deepEqual(opens.map(cmd => cmd.source), ['theater']);
  const tutorialLease = { leaseId: 'tutorial:queued', cancelled: false };
  host.openWindow({ source: 'tutorial', tutorialLease });
  host.openWindow({ source: 'audio', requireExpanded: false });
  host.openWindow({ source: 'tutorial' });
  tutorialLease.cancelled = true;
  theater.resolve({ accepted: true });
  await pending;
  assert.deepEqual(opens.map(cmd => cmd.source), ['theater', 'audio']);
  assert.equal(opens[1].requireExpanded, false);
  assert.equal(opens[1].desiredCompactState, undefined);
});

test('a cancelled tutorial preserves a cold auto open without borrowing guide expansion', async (t) => {
  const { host, opens, bundle } = await createTutorialLaunch(t);
  const pending = host.openWindow({ source: 'auto', auto: true });
  const tutorialLease = { leaseId: 'tutorial:queued', cancelled: false };
  host.openWindow({ source: 'tutorial', tutorialLease, desiredCompactState: 'options' });
  tutorialLease.cancelled = true;
  bundle.resolve();
  await pending;
  assert.deepEqual(opens.map(cmd => [cmd.source, cmd.requireExpanded, cmd.desiredCompactState]), [
    ['auto', false, undefined],
  ]);
});

test('a user-closed snapshot suppresses cold tutorial fallbacks before dispatch', async (t) => {
  const { host, opens, bundle } = await createTutorialLaunch(t, { suppressions: ['user-closed'] });
  const pending = host.openWindow({ source: 'auto' });
  host.openWindow({ source: 'theater' });
  host.openWindow({ source: 'tutorial' });
  bundle.resolve();
  await pending;
  assert.deepEqual(opens, []);
});

test('a rejected tutorial preserves a theater open queued before dispatch', async (t) => {
  const guide = deferred();
  const { host, opens, bundle } = await createTutorialLaunch(t, {}, guide);
  const pending = host.openWindow({ source: 'theater', desiredCompactState: 'input' });
  host.openWindow({ source: 'tutorial', desiredCompactState: 'options' });
  bundle.resolve();
  await flush();
  assert.deepEqual(opens.map(cmd => cmd.source), ['tutorial']);
  guide.resolve({ accepted: false, reason: 'storage-gate' });
  await pending;
  assert.deepEqual(opens.map(cmd => [cmd.source, cmd.desiredCompactState]), [
    ['tutorial', 'options'], ['theater', 'input'],
  ]);
});

for (const reply of ['rejected', 'accepted', 'closed', 'closed-snapshot', 'user-upgrade']) {
  test(`non-upgrading calls during a delegated tutorial stay coalesced (${reply})`, async (t) => {
    const guide = deferred();
    const { host, opens, bundle } = await createTutorialLaunch(t, {}, guide);
    const pending = host.openWindow({ source: 'tutorial', desiredCompactState: 'input' });
    bundle.resolve();
    await flush();
    assert.deepEqual(opens.map(cmd => cmd.source), ['tutorial']);
    assert.equal(host.openWindow({ source: 'theater', desiredCompactState: 'input' }), pending);
    host.openWindow({ source: 'audio' });
    host.openWindow({ source: 'auto' });
    assert.equal(host.getLaunchCoordinatorState().pendingIntent, null);
    if (reply === 'closed') host.closeWindow();
    if (reply === 'user-upgrade') host.openWindow({ source: 'user' });
    guide.resolve({
      accepted: reply === 'accepted',
      snapshot: {
        protocolVersion: 1, seq: 2, visible: false, surfaceMode: 'compact', ownerLease: null,
        suppressions: reply === 'closed-snapshot' ? ['user-closed'] : [],
      },
    });
    await pending;
    const expected = reply === 'rejected' ? ['tutorial', 'theater']
      : reply === 'user-upgrade' ? ['tutorial', 'user'] : ['tutorial'];
    assert.deepEqual(opens.map(cmd => cmd.source), expected);
  });
}

test('a suppressed tutorial leaves independent boot requests their own source and presentation', async (t) => {
  const { host, opens, bundle } = await createTutorialLaunch(t, {
    ownerLease: { owner: 'game', leaseId: 'game:round', desiredPresentation: 'minimized' },
  });
  const pending = host.openWindow({ source: 'audio', requireExpanded: false });
  host.openWindow({ source: 'tutorial', desiredCompactState: 'options' });
  host.openWindow({ source: 'theater', requireExpanded: false, desiredCompactState: 'input' });
  bundle.resolve();
  await pending;
  assert.deepEqual(opens.map(cmd => [cmd.source, cmd.requireExpanded, cmd.desiredCompactState]), [
    ['theater', false, 'input'],
  ]);
});

test('authoritative initial boot keeps bootPromise active during request-open: dedupes duplicate auto and upgrades explicit intent without clobbering bootPhase (2A & 2B)', async (t) => {
  const dispatchedOpenSources = [];
  const autoGate = deferred();
  const userGate = deferred();
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: false,
        renderActive: false,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        if (command.kind === 'request-open') {
          dispatchedOpenSources.push(command.source);
          if (command.source === 'auto') return autoGate.promise;
          return userGate.promise;
        }
        return Promise.resolve({ accepted: true });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;

  // 2A: First auto open passes readyGate and dispatches request-open:auto; second auto while in flight MUST coalesce (only 1 auto dispatched).
  const autoPromise1 = host.openWindow({ source: 'auto' });
  await flush();
  assert.deepEqual(dispatchedOpenSources, ['auto']);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'booting');

  const autoPromise2 = host.openWindow({ source: 'auto' });
  await flush();
  assert.deepEqual(dispatchedOpenSources, ['auto'], '2A: duplicate auto while request-open:auto is in flight must not send second request-open');

  // 2B: Explicit user open arrives while request-open:auto is still in flight; auto is rejected -> must NOT drop bootPhase to idle, must dispatch upgraded user open!
  const userPromise = host.openWindow({ source: 'user' });
  await flush();
  autoGate.resolve({
    accepted: false,
    reason: 'auto-suppressed',
    snapshot: {
      protocolVersion: 1,
      seq: 2,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['auto-show-suppressed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  await flush();
  assert.deepEqual(dispatchedOpenSources, ['auto', 'user'], '2B: queued explicit upgrade dispatches after auto settles');
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'booting', '2B: rejected auto must NOT clobber bootPhase to idle while upgraded user open is in flight');

  userGate.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 3,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  const [res1, res2, res3] = await Promise.all([autoPromise1, autoPromise2, userPromise]);
  assert.equal(res1.opened, true);
  assert.equal(res2.opened, true);
  assert.equal(res3.opened, true);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');
  assert.equal(page.overlay.hidden, false);
});

test('stale rejected boot attempt cancelled by closeWindow cannot clobber a newer boot attempt bootPhase', async (t) => {
  const attempt1Gate = deferred();
  const attempt2Gate = deferred();
  let openCalls = 0;
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: false,
        renderActive: false,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        if (command.kind === 'request-open') {
          openCalls += 1;
          return openCalls === 1 ? attempt1Gate.promise : attempt2Gate.promise;
        }
        return Promise.resolve({ accepted: true });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;

  const p1 = host.openWindow({ source: 'auto' });
  await flush();
  assert.equal(openCalls, 1);

  // Close cancels attempt #1, then attempt #2 immediately starts booting.
  host.closeWindow();
  const p2 = host.openWindow({ source: 'user' });
  await flush();
  assert.equal(openCalls, 2);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'booting');

  // Attempt #1 rejects AFTER attempt #2 is already booting -> must NOT clobber attempt #2's bootPhase!
  attempt1Gate.resolve({
    accepted: false,
    snapshot: {
      protocolVersion: 1,
      seq: 2,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['hide-all'],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  const r1 = await p1;
  assert.equal(r1.opened, false);
  assert.equal(r1.cancelled, true);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'booting', 'stale attempt #1 must not reset attempt #2 bootPhase to idle');

  attempt2Gate.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 3,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  const r2 = await p2;
  assert.equal(r2.opened, true);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');
});

test('closeWindow during hide-all with bare {accepted:true} keeps close token until async user-closed teardown so a subsequent openWindow is not cancelled', async (t) => {
  const openGate = deferred();
  const dispatchedKinds = [];
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: true,
        renderActive: true,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        dispatchedKinds.push(command.kind);
        if (command.kind === 'request-close') {
          // Bare { accepted: true } without inline snapshot; host pushes user-closed asynchronously later.
          return Promise.resolve({ accepted: true });
        }
        if (command.kind === 'request-open') return openGate.promise;
        return Promise.resolve({ accepted: true });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;
  let closedEvents = 0;
  page.w.addEventListener('react-chat-window:closed', () => { closedEvents += 1; });

  // 1) Temporary hide-all hides overlay and marks close teardown owed.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 2,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['hide-all'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(page.overlay.hidden, true);
  assert.equal(closedEvents, 0);
  assert.equal(page.parts.isAuthoritativeCloseTeardownOwed(), true);

  // 2) Local closeWindow() replies bare { accepted: true }; token must remain pending while teardown is owed.
  host.closeWindow();
  await flush();
  assert.equal(closedEvents, 0);

  // 3) User immediately requests openWindow(); async user-closed snapshot arrives and runs owed teardown ONCE
  //    WITHOUT double-bumping launchGeneration or cancelling openWindow().
  const reopenPromise = host.openWindow({ source: 'user' });
  await flush();
  assert.deepEqual(dispatchedKinds, ['request-close', 'request-open']);

  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 3,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['hide-all', 'user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(closedEvents, 1);
  assert.equal(page.parts.isAuthoritativeCloseTeardownOwed(), false);

  openGate.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 4,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  const reopenRes = await reopenPromise;
  assert.equal(reopenRes.opened, true, 'owed teardown for local close must not cancel subsequent reopen');
  assert.equal(reopenRes.cancelled, undefined);
  assert.equal(page.overlay.hidden, false);
});

test('in-flight explicit boot merges subsequent explicit intents against pendingIntent (user/input -> user/options -> user/input) and preserves causal order when visible:true push arrives early', async (t) => {
  const dispatchedOpens = [];
  const firstGate = deferred();
  const secondGate = deferred();
  let callIndex = 0;
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: false,
        renderActive: false,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        if (command.kind === 'request-open') {
          dispatchedOpens.push({
            source: command.source,
            desiredCompactState: command.desiredCompactState || null,
            clientSeq: command.clientSeq,
          });
          callIndex += 1;
          return callIndex === 1 ? firstGate.promise : secondGate.promise;
        }
        return Promise.resolve({ accepted: true });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;

  // 1) In-flight user/input -> user/options queues pendingIntent -> user/input merges against pendingIntent (wins back input).
  const p1 = host.openWindow({ source: 'user', desiredCompactState: 'input' });
  await flush();
  assert.equal(dispatchedOpens.length, 1);

  const p2 = host.openWindow({ source: 'user', desiredCompactState: 'options' });
  // Unsolicited visible:true arrives while bootPromise is still draining -> must NOT flip bootPhase to 'ready' early!
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 2,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'booting', 'early visible push must not let next open bypass queued pendingIntent');

  const p3 = host.openWindow({ source: 'user', desiredCompactState: 'input' });
  await flush();
  assert.equal(dispatchedOpens.length, 1, 'all concurrent opens stay coalesced behind active bootPromise');

  firstGate.resolve({ accepted: true });
  await flush();
  assert.equal(dispatchedOpens.length, 2);
  assert.equal(dispatchedOpens[1].desiredCompactState, 'input', 'latest explicit intent wins over intermediate queued options');

  secondGate.resolve({ accepted: true });
  const [r1, r2, r3] = await Promise.all([p1, p2, p3]);
  assert.equal(r1.opened, true);
  assert.equal(r2.opened, true);
  assert.equal(r3.opened, true);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');
});

test('consecutive double local closeWindow consumes entire close group on hide so a later unsolicited host hide still cancels reopen', async (t) => {
  const closeGate1 = deferred();
  const closeGate2 = deferred();
  const reopenGate = deferred();
  const laterOpenGate = deferred();
  let closeIdx = 0;
  let openIdx = 0;
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: true,
        renderActive: true,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        if (command.kind === 'request-close') {
          closeIdx += 1;
          return closeIdx === 1 ? closeGate1.promise : closeGate2.promise;
        }
        if (command.kind === 'request-open') {
          openIdx += 1;
          return openIdx === 1 ? reopenGate.promise : laterOpenGate.promise;
        }
        return Promise.resolve({ accepted: true });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;

  // Double local close (same group); hide snapshot arrives while close #2 reply is still pending.
  host.closeWindow();
  host.closeWindow();
  closeGate1.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 2,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  await flush();
  assert.equal(page.overlay.hidden, true);

  // User reopens successfully (close #2 IPC reply has STILL not arrived).
  const pReopen = host.openWindow({ source: 'user' });
  await flush();
  reopenGate.resolve({
    accepted: true,
    snapshot: {
      protocolVersion: 1,
      seq: 3,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  });
  const reopenRes = await pReopen;
  assert.equal(reopenRes.opened, true);
  assert.equal(page.overlay.hidden, false);

  // Start another open while visible, then an UNSOLICITED host hide arrives BEFORE close #2 reply ->
  // stale close #2 token was already consumed with its group, so unsolicited hide MUST cancel pending open!
  const pLaterOpen = host.openWindow({ source: 'user' });
  await flush();
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 4,
      visible: false,
      renderActive: false,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: ['user-closed'],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  laterOpenGate.resolve({ accepted: true });
  const laterRes = await pLaterOpen;
  assert.equal(laterRes.opened, false);
  assert.equal(laterRes.cancelled, true);
  assert.equal(laterRes.reason, 'stale-generation');

  closeGate2.resolve({ accepted: true });
  await flush();
});

test('setViewProps routes minimized through setChatSurfaceMode (honoring audio lease and shell collapse) and persists non-theater restorable mode while folded', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'compact' });
  const host = page.w.reactChatWindowHost;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  assert.equal(host.getChatSurfaceMode(), 'compact');

  // 1) Audio message active blocks setViewProps({ chatSurfaceMode: 'minimized' }) just like setChatSurfaceMode.
  page.parts.handleAudioMessageActiveChange(true, 'recording');
  host.setViewProps({ chatSurfaceMode: 'minimized' });
  assert.equal(host.getState().minimized, false, 'audio lease must block setViewProps minimize');
  assert.equal(page.shell.classList.contains('is-minimized'), false);

  // 2) Releasing audio lease allows setViewProps({ chatSurfaceMode: 'minimized' }) to collapse shell & commit state together.
  page.parts.handleAudioMessageActiveChange(false, 'idle');
  host.setViewProps({ chatSurfaceMode: 'minimized' });
  await page.clock.advance(1000);
  assert.equal(host.getState().minimized, true);
  assert.equal(page.shell.classList.contains('is-minimized'), true, 'shell must have .is-minimized when minimized via setViewProps');

  // 3) While folded as a Web page ball, non-theater setViewProps({ chatSurfaceMode: 'full' }) keeps ball folded AND persists 'full'.
  host.setViewProps({ chatSurfaceMode: 'full' });
  assert.equal(host.getState().minimized, true, 'page ball remains folded');
  assert.equal(page.shell.classList.contains('is-minimized'), true);
  assert.equal(host.getShellState().lastRestorableSurfaceMode, 'full');
  assert.equal(page.w.localStorage.getItem('neko.reactChatWindow.chatSurfaceMode'), 'full');

  // 4) Theater temporary compact override while folded must NOT overwrite persisted 'full' preference.
  host.setViewProps({
    theaterPresentation: { active: true, phase: 'performing', history: [], suggestedInputs: [] },
    chatSurfaceMode: 'compact',
  });
  assert.equal(host.getState().minimized, true);
  assert.equal(page.w.localStorage.getItem('neko.reactChatWindow.chatSurfaceMode'), 'full', 'theater override must not overwrite persisted user preference');
});

test('setViewProps expanded mode cancels in-flight full collapse started via setViewProps(minimized) without openWindow', async (t) => {
  const page = await createHostPage(t, { web: true, sameWindow: false, dataInitialMode: 'full' });
  const host = page.w.reactChatWindowHost;
  await host.openWindow({ source: 'user' });
  await page.clock.advance(50);
  assert.equal(host.getChatSurfaceMode(), 'full');

  host.setViewProps({ chatSurfaceMode: 'minimized' });
  assert.equal(page.parts.isMinimizeTransitioning, true);
  assert.equal(page.shell.classList.contains('is-collapsing'), true);

  // Expanded viewProps arrives before the 420ms collapse finishes (without calling openWindow).
  host.setViewProps({ chatSurfaceMode: 'compact', compactChatState: 'input' });
  assert.equal(page.parts.isMinimizeTransitioning, false);
  assert.equal(page.shell.classList.contains('is-collapsing'), false);
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(page.props.compactChatState, 'input');

  await page.clock.advance(1000);
  assert.equal(page.shell.classList.contains('is-minimized'), false, 'cancelled full collapse must not overwrite compact/input');
  assert.equal(host.getChatSurfaceMode(), 'compact');
  assert.equal(page.props.compactChatState, 'input');

  // Same-mode full -> minimized -> full within 420ms must also cancel the in-flight collapse even though surfaceModeChanged is false.
  host.setViewProps({ chatSurfaceMode: 'full' });
  assert.equal(host.getChatSurfaceMode(), 'full');
  host.setViewProps({ chatSurfaceMode: 'minimized' });
  assert.equal(page.parts.isMinimizeTransitioning, true, 'setViewProps(minimized) on full must start collapse without self-cancelling');
  assert.equal(page.shell.classList.contains('is-collapsing'), true);

  host.setViewProps({ chatSurfaceMode: 'full' });
  assert.equal(page.parts.isMinimizeTransitioning, false);
  assert.equal(page.shell.classList.contains('is-collapsing'), false);
  assert.equal(host.getChatSurfaceMode(), 'full');

  await page.clock.advance(1000);
  assert.equal(page.shell.classList.contains('is-minimized'), false, 'same-mode full request must cancel pending collapse');
  assert.equal(host.getChatSurfaceMode(), 'full');
});

test('closing a window that became visible during initial boot keeps bootPhase ready so late auto is ignored', async (t) => {
  const openGate = deferred();
  const dispatchedOpens = [];
  const desktopHost = {
    chatSurface: {
      getLatestSnapshot: () => ({
        protocolVersion: 1,
        seq: 1,
        visible: false,
        renderActive: false,
        surfaceMode: 'compact',
        effectiveSurfaceMode: 'compact',
        suppressions: [],
        ownerLease: null,
        hostKind: 'pet',
      }),
      dispatchCommand: (command) => {
        if (command.kind === 'request-open') {
          dispatchedOpens.push(command.source);
          return openGate.promise;
        }
        return Promise.resolve({
          accepted: true,
          snapshot: {
            protocolVersion: 1,
            seq: 3,
            visible: false,
            renderActive: false,
            surfaceMode: 'compact',
            effectiveSurfaceMode: 'compact',
            suppressions: ['user-closed'],
            ownerLease: null,
            hostKind: 'pet',
          },
        });
      },
    },
  };

  const page = await createHostPage(t, { sameWindow: true, desktopHost });
  const host = page.w.reactChatWindowHost;

  const pBoot = host.openWindow({ source: 'auto' });
  await flush();
  assert.deepEqual(dispatchedOpens, ['auto']);
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'booting');

  // Host pushes visible:true before request-open IPC replies -> window is shown (openTransitionsCount = 1), still booting.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: {
      protocolVersion: 1,
      seq: 2,
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      effectiveSurfaceMode: 'compact',
      suppressions: [],
      ownerLease: null,
      hostKind: 'pet',
    },
  }));
  assert.equal(page.overlay.hidden, false);
  assert.equal(host.getLaunchCoordinatorState().openTransitionsCount, 1);

  // User closes while initial request-open IPC is still pending -> bootPhase must preserve 'ready' (not drop back to 'idle').
  host.closeWindow();
  await flush();
  assert.equal(host.getLaunchCoordinatorState().bootPhase, 'ready');
  openGate.resolve({ accepted: true });
  await pBoot;

  // Late auto open after close MUST be ignored without sending another request-open.
  const lateAuto = await host.openWindow({ source: 'auto' });
  assert.equal(lateAuto.ignored, true);
  assert.equal(lateAuto.reason, 'already-ready-auto');
  assert.deepEqual(dispatchedOpens, ['auto']);
});
