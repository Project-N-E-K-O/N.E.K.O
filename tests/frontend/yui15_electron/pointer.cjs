'use strict';

// Assemble the same IPC owners used by the desktop application. Browser
// pages are the runner's temporary, local pages. No OS cursor is moved.
const path = require('node:path');
const assert = require('node:assert/strict');

function register(context) {
  const { pc, windows, windowManager } = context;
  const { createWindowControlIpc, registerWindowHostIpc } = require(path.join(pc, 'src/main/window-host-ipc'));
  const { WINDOW_CONTROL_CHANNELS, SUBTITLE_CHANNELS, PET_CHANNELS } = require(path.join(pc, 'src/ipc-channels'));
  const noop = () => {};
  let point;
  const shared = {
    applyTopOn: noop,
    onManagedWindowBroughtToFront: noop,
    isLinuxWaylandRuntime: () => false,
    isHideAllUIHiddenActive: () => false,
    getOriginalUrl: () => context.origin || windows.pet.webContents.getURL(),
    resetToastIdleTimer: noop,
    ...context,
  };
  // A fresh standalone compact window has no saved anchor. Its layout
  // (including transparent margins) waits for the pet's first real bounds.
  const { createModelVisibilityIpcController } = require(path.join(pc, 'src/main/pet/model-visibility-ipc-controller'));
  createModelVisibilityIpcController(shared).registerAvatarBoundsIpc();
  const control = createWindowControlIpc({
    ...shared, WINDOW_CONTROL_CHANNELS, SUBTITLE_CHANNELS, PET_CHANNELS,
    allowUnverifiedWaylandSetShape: false,
  });
  const host = registerWindowHostIpc({
    ...shared, ...control,
    getGlobalCursorScreenPoint: options => point ?? context.getGlobalCursorScreenPoint?.(options) ?? options.electronPoint,
  });
  const ignored = win => host._ignoreStateByWindow.get(win.id);
  windowManager.setMouseInputCoordinator?.({
    getIgnoreMouseEvents: win => win && !win.isDestroyed() ? ignored(win) : null,
    setIgnoreMouseEvents: (win, ignore, options, source) =>
      host.setWindowIgnoreMouseEvents(win, ignore, options, source || 'window-manager'),
  });
  return {
    ...host, control, ignored,
    at(win, x, y) {
      const bounds = win.getContentBounds();
      point = { x: bounds.x + Math.round(x), y: bounds.y + Math.round(y), cursorSource: 'fixture' };
      return point;
    },
    resetPoint() { point = null; },
  };
}

// Run with run.cjs --scenario tests/frontend/yui15_electron/pointer.cjs
// and --day 1, 7 or 14. Add --choice feed on day 1 to exit mid-close-up.
// Observe the main-process ignore state *before*
// sending a click. sendInputEvent alone can bypass native click-through.
module.exports = async function checkPointer(ctx) {
  const {
    pointer, day, choice, pet, chat, wait, evaluate, click, delay, report, sameWindow, sameWindowChatHost, BrowserWindow,
  } = ctx;
  const bar = day === 1 ? await require('./day1.cjs').watchDayOne(ctx) : null;
  assert.notEqual(pet.id, chat.id);
  assert.equal(!!sameWindowChatHost, sameWindow);
  if (sameWindow) {
    assert.ok(sameWindowChatHost.isSurface(chat));
    assert.equal(chat.getHostWindow(), pet);
    assert.ok(sameWindowChatHost.isSurfaceWebContents(chat.webContents));
    assert.ok(!BrowserWindow.getAllWindows().some(win => win.webContents === chat.webContents));
  } else {
    assert.ok(BrowserWindow.getAllWindows().includes(chat));
  }
  const points = report.hits = [];
  const action = id => '#yui15-guide [data-yui15-action="' + id + '"]';
  const step = id => wait(pet, id, key => document.querySelector('#yui15-guide')?.dataset.step === key, id);
  async function hit(label, target, ignore, win = pet, expectChat = win === chat && !ignore) {
    const [x, y] = typeof target === 'string'
      ? await wait(win, label, selector => {
        const el = document.querySelector(selector);
        if (!el?.getClientRects().length) return;
        const r = el.getBoundingClientRect();
        const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
        return el.contains(document.elementFromPoint(x, y)) ? [x, y] : null;
      }, target) : target;
    const other = win === pet ? chat : pet;
    const origin = win.getContentBounds(), below = other.getContentBounds();
    // Offscreen views never receive the OS's matching hover in the
    // overlapping renderer. Forward the same physical sample to both.
    for (const dx of [-14, -9, -3, 0]) {
      const pt = pointer.at(win, x + dx, y);
      const ox = pt.x - below.x, oy = pt.y - below.y;
      if (ox >= 0 && oy >= 0 && ox < below.width && oy < below.height)
        other.webContents.sendInputEvent({ type: 'mouseMove', x: ox, y: oy });
      win.webContents.sendInputEvent({ type: 'mouseMove', x: x + dx, y });
      await delay(48);
    }
    // The desktop poller throttles transitions back to transparent. Keep
    // the same pointer sample through startup and allow it to settle.
    await delay(350);
    const hostDecision = () => sameWindowChatHost?.getInputArbiter().getAppliedDecision(pet);
    const settled = () => pointer.ignored(win) === ignore && (!sameWindow || hostDecision()?.chatHit === expectChat);
    for (let n = 0; n < 14 && !settled(); ++n) await delay(100);
    const ignored = pointer.ignored(win);
    const top = await evaluate(win, (x, y) => {
      const el = document.elementFromPoint(x, y);
      return el?.id || el?.tagName;
    }, x, y);
    const entry = { label, x, y, top, ignored, otherVisible: other.isVisible(),
      otherIgnored: pointer.ignored(other), origin, below };
    if ((ignored === true) !== ignore) entry.details = await evaluate(win, () => ({
      state: document.body.className, locked: window.live2dManager?.isLocked,
      buttons: [...document.querySelectorAll('#yui15-guide button')].filter(b => b.getClientRects().length)
        .map(b => [b.dataset.yui15Action, b.getBoundingClientRect().x, b.getBoundingClientRect().y]),
    }));
    entry.visible = win.isVisible();
    points.push(entry);

    if (sameWindow) {
      // WebContentsView owns a clipped region, not an OS ignore flag. The
      // pet's native window must accept the point on the view's behalf.
      const decision = hostDecision();
      const screenPoint = { x: origin.x + x, y: origin.y + y };
      entry.host = {
        parent: chat.getHostWindow()?.id, source: decision?.source, ignored: decision?.ignore,
        chatHit: decision?.chatHit, contains: sameWindowChatHost.isPointInChatInput(screenPoint),
        input: chat.isInputActive(), visible: chat.isVisible()
      };
      if (entry.host.contains !== expectChat || entry.host.chatHit !== expectChat) {
        entry.overlap = await evaluate(pet, () => ({
          avatar: window.live2dManager?.getModelScreenBounds?.(),
          obstacles: window.NekoYui15Chat?.obstacles?.(),
          controls: [...document.querySelectorAll('.y15-confirm, .y15-confirm footer, .y15-confirm button')]
            .map(el => [el.dataset.yui15Action || el.tagName, el.getBoundingClientRect().toJSON()])
        }));
        entry.overlap.chat = await evaluate(chat, () => ({
          surface: window.__nekoDesktopCompactLayout?.surfaceScreenRect,
          hasAnchor: !!localStorage.getItem('neko.reactChatWindow.desktopCompactSurfacePosition')
        }));
      }
      assert.equal(entry.host.parent, pet.id, label);
      assert.equal(entry.host.contains, expectChat, label + ' chat shape');
      assert.equal(entry.host.chatHit, expectChat, label + ' chat ticket');
      if (expectChat) {
        assert.equal(entry.host.input, true, label);
        assert.equal(entry.host.visible, true, label);
        assert.equal(entry.host.ignored, false, label + ' native host');
        assert.equal(entry.host.source, 'same-window-chat-hit', label + ' input owner');
      }
    } else if (win === pet && !ignore && entry.otherVisible) {
      // A direct sendInputEvent to the pet bypasses overlapping windows.
      const offsetX = origin.x + x - below.x, offsetY = origin.y + y - below.y;
      if (offsetX >= 0 && offsetY >= 0 && offsetX < below.width && offsetY < below.height)
        assert.equal(entry.otherIgnored, true, label + ' overlaps the compact window input');
    }
    assert.equal(ignored, ignore, label);
    return entry;
  }
  async function press(key) {
    const sample = await hit(key, action(key), false);
    if (key === 'skip') {
      const corner = await evaluate(pet, selector => {
        const el = document.querySelector(selector);
        const { right, top } = el.getBoundingClientRect();
        const page = getComputedStyle(document.documentElement);
        const inset = name => parseFloat(page.getPropertyValue('--neko-pet-visible-' + name)) || 0;
        return el.parentElement.id === 'yui15-guide' && el.getAttribute('aria-haspopup') === 'dialog' &&
          getComputedStyle(el).position === 'fixed' &&
          Math.abs(top - inset('top')) <= 24 && Math.abs(innerWidth - right - inset('right-inset')) <= 28;
      }, action(key));
      assert.ok(corner, 'The skip control must stay in the visible upper corner, clear of the moving card');
      const first = points.find(entry => entry.label === key);
      assert.deepEqual([sample.x, sample.y], [first.x, first.y], 'The skip control moved during the lesson');
    }
    await click(pet, action(key));
  }
  async function escape() {
    pet.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Escape' });
    pet.webContents.sendInputEvent({ type: 'keyUp', keyCode: 'Escape' });
    await delay(300);
  }
  async function theme(selector, marker) {
    const result = await evaluate(pet, (selector, marker) => {
      const root = document.documentElement;
      const prior = root.getAttribute('data-theme');
      const el = document.querySelector(selector);
      if (!el?.classList.contains(marker)) return false;
      const palette = node => {
        const style = getComputedStyle(node);
        // An iframe's document paints its own foreground.
        return [style.background, node.tagName === 'IFRAME' ? null : style.color,
          style.borderStyle === 'none' ? null : style.borderColor, style.boxShadow].join('|');
      };
      try {
        for (const color of ['light', 'dark']) {
          root.dataset.theme = color;
          const decorated = palette(el);
          el.classList.remove(marker);
          const original = palette(el);
          el.classList.add(marker);
          if (decorated !== original) return { color, decorated, original };
        }
        return true;
      } finally {
        if (prior == null) root.removeAttribute('data-theme');
        else root.dataset.theme = prior;
      }
    }, selector, marker);
    assert.equal(result, true, JSON.stringify(result));
  }

  report.room = {};
  async function checkRoom(phase) {
    const room = await wait(pet, 'room ' + phase, () => {
      const image = document.querySelector('body > img.y15-room');
      if (!image?.complete || !image.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return;
      const style = getComputedStyle(image);
      const { x, y, width, height } = image.getBoundingClientRect();
      return {
        natural: [image.naturalWidth, image.naturalHeight], viewport: [innerWidth, innerHeight],
        bounds: [x, y, width, height], position: style.position, pointerEvents: style.pointerEvents
      };
    });
    report.room[phase] = room;
    assert.ok(room.natural.every(size => size > 0), 'The room image failed to load');
    assert.deepEqual(room.bounds, [0, 0, ...room.viewport]);
    assert.equal(room.position, 'fixed');
    assert.equal(room.pointerEvents, 'none');
    assert.ok(await evaluate(pet, () => document.getElementById('live2d-container')?.classList.contains('y15-room-host')
      && !!document.querySelector('body > .y15-room-input.neko-dialog')), 'Opaque scenery must own blank desktop clicks');
  }
  const keys = ['btn-mic', 'btn-settings', 'btn-social', 'btn-goodbye', 'lock-icon'];
  const rail = report.rail = { samples: [] };
  async function measureRail(label) {
    const snapshot = await evaluate(pet, ids => {
      const host = document.getElementById('live2d-floating-buttons');
      const bounds = window.live2dManager.currentModel.getBounds();
      const visible = el => el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
      const obstacles = [...document.querySelectorAll(
        '#yui15-guide .y15-panel, #yui15-guide .y15-skip-corner, #yui15-guide .y15-caption, #yui15-guide iframe'
      )].filter(visible);
      const controls = ids.map(id => {
        const el = document.getElementById('live2d-' + id);
        const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
        const overlap = obstacles.filter(node => {
          const b = node.getBoundingClientRect();
          return b.left < r.right && b.right > r.left && b.top < r.bottom && b.bottom > r.top;
        }).map(node => node.className);
        return { id, x, y, top: r.top, bottom: r.bottom, overlap,
          inView: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight,
          reachable: visible(el) && el.contains(document.elementFromPoint(x, y)) };
      });
      return { side: host.dataset.nkSide, center: (bounds.left + bounds.right) / 2, controls };
    }, keys);
    rail.samples.push({ label, ...snapshot });
    assert.equal(snapshot.side, rail.entry.side, label + ' changed sides');
    for (const [i, control] of snapshot.controls.entries()) {
      const name = label + ' ' + control.id;
      assert.ok(control.inView && control.reachable, name + ' hidden, clipped or covered');
      assert.deepEqual(control.overlap, [], name + ' overlaps guide content');
      assert.ok(snapshot.side === 'left' ? control.x < snapshot.center : control.x > snapshot.center, name);
      assert.ok(Math.abs(control.x - snapshot.controls[0].x) <= 1, name + ' left its column');
      if (i) assert.ok(control.top >= snapshot.controls[i - 1].bottom, name + ' out of order');
    }
    return snapshot.controls;
  }
  function samePosition(before, after, label) {
    for (const [i, key] of keys.entries()) {
      assert.ok(Math.abs(before[i].x - after[i].x) <= 2 && Math.abs(before[i].y - after[i].y) <= 2,
        label + ' moved ' + key);
    }
  }
  // Compare every painted position while the panel opens or the actor leans in.
  // Matching only the two endpoints would miss a rail that jumps and returns.
  async function openWithSteadyRail(win, selector, target) {
    const tracking = evaluate(pet, (ids, stepId) => new Promise(resolve => {
      const host = document.getElementById('live2d-floating-buttons');
      const buttons = ids.map(id => document.getElementById('live2d-' + id));
      const anchor = buttons.map(el => el.getBoundingClientRect());
      const side = host.dataset.nkSide;
      const limit = performance.now() + 10000;
      let end, frames = 0, drift = 0, flipped = false;
      function sample(now) {
        frames++;
        if (!end && document.getElementById('yui15-guide')?.dataset.step === stepId) end = now + 900;
        if (host.dataset.nkSide !== side) flipped = true;
        buttons.forEach((el, i) => {
          const r = el.getBoundingClientRect();
          drift = Math.max(drift, Math.abs(r.x - anchor[i].x), Math.abs(r.y - anchor[i].y));
        });
        if (now < limit && (!end || now < end)) requestAnimationFrame(sample);
        else resolve({ frames, drift, flipped, complete: !!end && now >= end });
      }
      requestAnimationFrame(sample);
    }), keys, target);
    await click(win, selector);
    await step(target);
    const motion = rail[target] = await tracking;
    assert.ok(motion.complete && motion.frames > 1, 'Missing toolbar samples at ' + target);
    assert.ok(!motion.flipped && motion.drift <= 2, 'Toolbar jumped during ' + target);
  }
  async function checkRail(label) {
    // Real hover only. Never activate the mic, social, lock or goodbye action.
    const model = await evaluate(pet, feeding => {
      // During the close-up the lower torso legitimately sits behind chat.
      // The mouth, measured by the actual practice, must remain reachable.
      if (feeding) {
        const r = document.querySelector('.yui15-d01-ring.is-feeding').getBoundingClientRect();
        const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
        return r.width && document.elementFromPoint(x, y) === window.live2dManager.pixi_app.view ? [x, y] : null;
      }
      const r = window.live2dManager.currentModel.getBounds();
      return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 3)];
    }, label === 'feeding');
    assert.ok(model, label + ' has no visible avatar target');
    await hit(label + ' avatar hover', model, false);
    const before = await measureRail(label);
    for (const id of keys) {
      const selector = '#live2d-' + id;
      const point = await hit((label === 'intro' ? 'side' : label) + ' ' + id, selector, false);
      assert.ok(await evaluate(pet, (sel, x, y) => {
        const el = document.querySelector(sel);
        return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) &&
          el.contains(document.elementFromPoint(x, y));
      }, selector, point.x, point.y), 'Lost the control during hover: ' + id);
    }
    const after = await measureRail(label + ' settled');
    samePosition(before, after, label + ' hover');
    return after;
  }
  await wait(pet, 'model', () => !!window.live2dManager?.currentModel);
  rail.entry = await wait(pet, 'native toolbar', () => {
    const side = document.getElementById('live2d-floating-buttons')?.dataset.nkSide;
    const m = window.live2dManager;
    return side && { side, frozen: !!m._freezeFloatingButtonsPosition, tokens: m._floatingButtonsPositionFreezeTokens?.size || 0 };
  });
  assert.ok(['left', 'right'].includes(rail.entry.side));
  await step('intro');
  await checkRoom('intro');
  if (bar) await bar.opening();
  await theme('#yui15-guide .y15-panel', 'neko-dialog');
  // The restored compact bar can occupy the original edge sample. Check
  // against the PC's real padded input shape, before sending any pointer
  // event. Only consider points that also passed while the room was up.
  const edgePoints = [[15, 700], [15, 425], [15, 225]];
  function freeEdges(points) {
    if (!sameWindow || !chat.isInputActive()) return points;
    const { x, y } = pet.getContentBounds();
    return points.filter(([px, py]) => !chat.containsInputPoint({ x: x + px, y: y + py }));
  }
  await hit('card', action('start'), false);
  await hit('clear center', [570, 690], false);
  const edges = freeEdges(edgePoints).slice(0, sameWindow ? 2 : 1);
  assert.ok(edges.length, 'No exposed desktop edge beside the compact view');
  const [empty, reserve] = edges;
  await hit('clear edge', empty, false);
  if (reserve) await hit('clear backup edge', reserve, false);

  await checkRail('intro');
  await press('skip');
  await theme('#yui15-guide .y15-confirm', 'dialog-overlay');
  await hit('confirmation backdrop', empty, false);
  assert.equal(await evaluate(pet, () => document.activeElement?.dataset.yui15Action), 'back');
  for (const key of ['stop', 'skip-day', 'later', 'back']) await hit('confirmation ' + key, action(key), false);
  await escape();
  assert.equal(await evaluate(pet, () => document.activeElement?.dataset.yui15Action), 'skip');
  await hit('escape restored', empty, false);
  await press('skip');
  await press('back');
  await hit('button restored', empty, false);
  await press('start');
  if (day === 14) {
    const draw = '#yui15-guide [data-yui15-choice="draw"]';
    await hit('draw option', draw, false);
    await click(pet, draw);
    await step('draw');
    await theme('iframe.yui15-d14-board', 'neko-dialog');
    await hit('drawing', 'iframe.yui15-d14-board', false);
    await hit('outside drawing', empty, false);
  } else if (day === 7) {
    await step('quick');
    // The camera first travels from the previous line to the menu shot.
    // Start the pointer approach only after that 440 ms pan completes.
    await delay(600);
    const beforeMenu = await measureRail('before menu');
    const menu = await hit('menu', '#live2d-btn-settings', false);
    assert.ok(await evaluate(pet, (x, y) => document.getElementById('live2d-btn-settings')
      .contains(document.elementFromPoint(x, y)), menu.x, menu.y), 'Settings moved away from the pointer');
    await openWithSteadyRail(pet, '#live2d-btn-settings', 'memory');
    await hit('memory', '#live2d-menu-memory', false);
    samePosition(beforeMenu, await measureRail('menu open'), 'Opening settings');
    await click(pet, '#live2d-menu-memory');
    await step('recent');
    await theme('iframe.yui15-d07-editor', 'neko-dialog');
    await hit('editor', 'iframe.yui15-d07-editor', false);
    await hit('outside editor', empty, false);
  } else {
    await bar.cue(101);
    await step('send');
    const send = '#react-chat-window-root[data-yui15-practice] .send-button-circle';
    await wait(chat, 'compact layout', () => !!window.__nekoDesktopCompactLayout?.surface);
    await hit('compact clear', [60, 120], true, chat);
    const pos = await hit('compact send', send, false, chat);
    const a = pet.getContentBounds(), b = chat.getContentBounds();
    const center = [b.x - a.x + pos.x, b.y - a.y + pos.y];
    assert.ok(center[0] >= 0 && center[0] < a.width && center[1] >= 0 && center[1] < a.height);
    if (sameWindow) {
      assert.ok(chat.isVisible(), 'The hosted view did not open');
      await hit('pet hosting compact', center, false, pet, true);
    } else {
      assert.ok(chat.isVisible(), 'The standalone compact window did not open');
      await hit('pet above compact', center, true);
    }
    await click(chat, send);
    await bar.cue(102);
    await step('plus');
    const plus = '#react-chat-window-root[data-yui15-practice] .compact-input-tool-toggle';
    await hit('compact plus', plus, false, chat);
    if (choice === 'feed') {
      await click(chat, plus);
      await bar.cue(103);
      await step('sugar');
      const candy = '#react-chat-window-root[data-yui15-practice] [data-compact-tool-id="lollipop"]';
      await hit('candy', candy, false, chat);
      const initial = await measureRail('before candy');
      await openWithSteadyRail(chat, candy, 'feed');
      const close = await checkRail('feeding');
      samePosition(initial, close, 'Close-up');
    }
  }
  // A new reply can still be repositioning the card as it settles.
  await delay(600);
  await checkRoom('lesson');
  if (day !== 1 || choice !== 'feed') await checkRail('lesson');
  await hit('exit approach', [12, 695], false);
  await press('skip');
  // The practice bubbles may now be over the centre of the pet renderer.
  if (day === 1) {
    for (const key of ['stop', 'skip-day', 'back']) await hit('exit ' + key, action(key), false);
  }
  await press('later');
  await wait(pet, 'closed', () => !document.querySelector('#yui15-guide'));
  if (bar) await bar.restored();
  report.room.removed = await evaluate(pet, () => !document.querySelector('.y15-room'));
  assert.ok(report.room.removed, 'The room should leave with the guide');
  assert.ok(await evaluate(pet, () => !document.querySelector('.y15-room-host, .y15-room-input')), 'Release the desktop after leaving');
  // The reopen acknowledgement can precede the webview's first input
  // geometry. Let the real PC region arrive before choosing the exit point.
  if (sameWindow) {
    await evaluate(pet, () => window.NekoYui15Cover?.settled());
    const ready = () => chat.isInputActive() && chat.getInputScreenRects().length > 0;
    for (let i = 0; i < 30 && !ready(); ++i) await delay(50);
    if (report.start[1].visible) assert.ok(ready(), 'The hosted chat never regained its native input region');
  }
  const [exitEdge] = freeEdges(edges);
  report.room.edges = { checked: edges, exit: exitEdge };
  assert.ok(exitEdge, 'The restored chat occupies every verified desktop edge');
  await hit('after exit', exitEdge, true);
  rail.exit = await evaluate(pet, () => {
    const m = window.live2dManager;
    return { side: document.getElementById('live2d-floating-buttons').dataset.nkSide,
      frozen: !!m._freezeFloatingButtonsPosition, tokens: m._floatingButtonsPositionFreezeTokens?.size || 0 };
  });
  assert.deepEqual(rail.exit, rail.entry, 'The temporary framing did not release its toolbar');
  pointer.resetPoint();
  return { day, points: points.length };
};
module.exports.register = register;
