'use strict';

// Run from the repository root with an installed Chromium and QA_PYTHON.
// No access to a user's settings, character files or window manager.
const assert = require('node:assert/strict');
const path = require('node:path');
const { withHome, progress } = require('./session.cjs');
const { button, enter } = require('./check.cjs');

const { record } = require('./record.cjs');
const { parseArgs } = require('node:util');

const layer = '#yui15-guide';
const choice = id => '[data-yui15-choice="' + id + '"]';

async function step(session, name, selector, target = session.page) {
  await session.page.locator(layer + '[data-step="' + name + '"]').waitFor({ timeout: 25000 });
  if (target !== session.page) {
    await target.locator('[data-yui15-relay] .click-guide-card').waitFor({ timeout: 9000 });
  }
  if (selector) await target.locator(selector).first().waitFor({ state: 'visible' });
  // The ring and its canvas become active on the next paint after the text.
  await target.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  if (session.recording) await target.waitForTimeout(name === 'outro' ? 3000 : 1700);
  await target.screenshot({ path: path.join(session.out, name + '.png') });
  if (selector) await target.locator(selector).first().click({ timeout: 5000 });
}

async function start(session, day) {
  if (session.recording) await session.page.waitForTimeout(2250);
  else await enter(session, day, 'replay');
  await session.page.locator(button('start')).click();
}

async function exitReplay(session, stepKey) {
  const { page } = session;
  await page.locator(button('skip')).click();
  await page.locator(button('back')).click();
  await page.locator(layer + '[data-step="' + stepKey + '"]').waitFor();
  await page.locator(button('skip')).click();
  await page.locator(button('later')).click();
  await page.locator(layer).waitFor({ state: 'detached' });
}

async function webTrip(session) {
  const { page } = session;
  await start(session, 9);
  await step(session, 'unavailable', button('next'));
  await step(session, 'choice', choice('stay'));
  await step(session, 'outro', button('finish'));
  await page.locator(layer).waitFor({ state: 'detached' });
  await start(session, 9);
  await step(session, 'unavailable');
  await exitReplay(session, 'unavailable');
  assert.equal(await page.locator('.yui15-d09-trip').count(), 0);
}

async function desktopTrip(session) {
  const { page, context, report, origin, screenshot } = session;
  // Only the desktop capability and settings endpoint are synthetic. The
  // actual model, drag handlers, edge transition and menu are unmodified.
  let enabled = false;
  const changes = report.edgeChanges = [];
  await context.route(origin + '/api/widget-mode/**', async route => {
    const request = route.request();
    if (request.method() === 'POST') {
      assert.equal(new URL(request.url()).pathname, '/api/widget-mode/enabled');
      enabled = request.postDataJSON().enabled;
      changes.push(enabled);
    }
    await route.fulfill({ json: { success: true, state: { enabled, stealthEnabled: false } } });
  });
  await page.evaluate(() => { window.__NEKO_DESKTOP_RUNTIME__ = true; });
  await start(session, 9);
  await step(session, 'star', '#live2d-btn-settings');
  await step(session, 'settings', '#live2d-menu-all-settings');
  await step(session, 'avatar', '[data-nk-nav="avatar"]');
  await step(session, 'enable', '.nk-setrow:has([data-neko-setting="edgePeekEnabled"])');
  await step(session, 'close', '#neko-settings-window .nk-titlebar .nk-winbtn--close');
  await step(session, 'drag');
  assert.deepEqual(changes, [true]);
  const drag = async (x, y, tx, ty) => {
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(tx, ty, { steps: 32 });
    await page.mouse.up();
  };
  const [x, y] = await page.evaluate(() => {
    const r = window.live2dManager.currentModel.getBounds();
    return [r.x + r.width / 2, r.y + r.height / 3];
  });
  const { width, height } = page.viewportSize();
  await drag(x, y, width - 1, height / 2);
  await page.waitForFunction(() => window.live2dManager.getLive2DPeekHostStageInfo()?.phase === 'peeking');
  await page.locator('.yui15-d09-open').waitFor();
  await screenshot('peek');
  await step(session, 'choice', choice('back'));
  await step(session, 'pull');
  const b = await page.evaluate(() => window.live2dManager.getLive2DPeekHostStageInfo().visibleBounds);
  await drag((b.left + b.right) / 2, b.top + b.height * .32, width * .745, height * .535);
  await page.waitForFunction(() => !window.live2dManager.isLive2DPeekActive());
  await step(session, 'outro', button('finish'));
  assert.deepEqual(changes, [true]);
}

async function candy(session, cancel) {
  const { context, page, report, out } = session;
  const saves = [];
  context.on('request', request => {
    const route = new URL(request.url()).pathname;
    if (request.method() !== 'GET' && route.includes('card-face')) saves.push(route);
  });
  await start(session, 10);
  await step(session, 'star', '#live2d-btn-settings');
  await step(session, 'settings', '#live2d-menu-all-settings');
  await step(session, 'character', '[data-nk-nav="character"]');
  const [cards] = await Promise.all([
    page.waitForEvent('popup', { timeout: 12000 }),
    step(session, 'card', '.nk-set__card:has([data-i18n="avatarMenu.settings.character.card"])'),
  ]);
  await cards.waitForURL('**/character_card_manager*');
  await session.focusWindow?.(cards);
  await step(session, 'select', '.chara-card-item.active .card-avatar, .chara-list-item.active .list-name', cards);
  await cards.locator('.catgirl-panel-card-image').hover({ timeout: 8000 });
  assert.equal(await cards.locator('.driver-popover:visible').count(), 0);
  const [editor] = await Promise.all([
    cards.waitForEvent('popup', { timeout: 12000 }),
    step(session, 'edit', 'button[data-i18n="character.editCardFace"]', cards),
  ]);
  await editor.waitForURL('**/card_maker?*');
  assert.equal(new URL(editor.url()).searchParams.get('mode'), 'maker');
  await session.focusWindow?.(editor);
  await step(session, 'sugar', null, editor);
  assert.equal(context.pages().filter(p => new URL(p.url()).pathname === '/card_maker').length, 1);
  if (cancel) {
    if (session.focusWindow) await session.focusWindow(page);
    else await page.bringToFront();
    await exitReplay(session, 'sugar');
    await editor.locator('[data-yui15-relay]').waitFor({ state: 'detached', timeout: 8000 });
    await cards.waitForFunction(() => !document.documentElement.hasAttribute('data-neko-click-guide-inspection'));
    assert.equal(await editor.locator('.sticker-placed').count(), 0);
  } else {
    let mouthOffset = 130;
    if (session.recording) {
      // The portrait is the stock synthetic character from host.py. Check
      // its source after the window switch, before changing the framing.
      const preview = await editor.locator('#card-portrait-area').boundingBox();
      const headroom = await editor.locator('#card-portrait-canvas').evaluate(canvas => {
        const { width, height } = canvas;
        const rgba = canvas.getContext('2d').getImageData(0, 0, width, height).data;
        const index = rgba.findIndex((v, i) => i % 4 === 3 && v > 80);
        return Math.floor(index / (4 * width)) / height;
      });
      assert.ok(headroom > .015 && headroom < .30, 'Clipped or missing Live2D source after resize');
      const cx = preview.x + preview.width / 2;
      const cy = preview.y + preview.height * .39;
      const shift = Math.round(preview.height * .14);
      await editor.mouse.move(cx, cy);
      for (let i = 0; i < 9; i++) {
        await editor.mouse.wheel(0, -100);
        await editor.waitForTimeout(75);
      }
      const zoom = Number(await editor.locator('#portrait-scale').inputValue()) / 100;
      assert.ok(zoom > 1.30 && zoom <= 1.45);
      await editor.mouse.down();
      await editor.mouse.move(cx, cy + shift, { steps: 32 });
      await editor.mouse.up();
      assert.ok(Number(await editor.locator('#offset-y').inputValue()) > 65);
      await editor.waitForTimeout(880);
      await editor.screenshot({ path: path.join(out, 'framed.png') });
      // In this fixture only, the mouth lies about 17% of the distance from
      // the ears to the shoes. Aim the edge of the lollipop at it.
      const mouth = headroom + .17 * (1 - 2 * headroom);
      mouthOffset = (.5 - mouth) * preview.height * zoom - shift - 12;
      report.framing = { headroom, shift, zoom, mouthOffset };
    }
    await editor.locator('#sticker-grid [data-sticker-src*="/avatar-tools/lollipop/"]').click();
    await step(session, 'drag', null, editor);
    const selected = editor.locator('.sticker-placed.selected');
    const box = await selected.boundingBox();
    assert.ok(box);
    const x = box.x + box.width / 2, y = box.y + box.height / 2;
    await editor.mouse.move(x, y);
    await editor.mouse.down();
    const toMouth = [x + 26, y - mouthOffset];
    await editor.mouse.move(...toMouth, { steps: session.recording ? 39 : 12 });
    await editor.mouse.up();
    const after = await selected.boundingBox();
    assert.ok(after.y < box.y - 50);
    const variant = '#sticker-switch-variant-btn';
    await step(session, 'bite', variant, editor);
    await editor.waitForSelector('.sticker-placed.selected[src*="tertiary-icon"]');
    await editor.screenshot({ path: path.join(out, 'bitten.png') });
    if (session.recording) await editor.waitForTimeout(1400);
    if (session.focusWindow) await session.focusWindow(page);
    else await page.bringToFront();
    await step(session, 'returnHome', '#neko-settings-window .nk-titlebar .nk-winbtn--close');
    await page.locator('#neko-settings-window').waitFor({ state: 'detached' });
    await step(session, 'choice', choice('restore'));
    if (session.focusWindow) await session.focusWindow(editor);
    else await editor.bringToFront();
    await step(session, 'repair', variant, editor);
    await editor.waitForSelector('.sticker-placed.selected[src*="primary-icon"]');
    await step(session, 'leave', '#back-btn', editor);
    if (session.focusWindow) await session.focusWindow(page);
    else await page.bringToFront();
    await step(session, 'outro', button('finish'));
  }
  assert.deepEqual(saves, []);
  report.savedCards = saves.length;
}

async function main() {
  const { values, positionals } = parseArgs({ allowPositionals: true, options: {
    record: { type: 'boolean' }, out: { type: 'string' }, python: { type: 'string' },
  } });
  const [mode, out = values.out || process.env.QA_OUT] = positionals;
  assert.ok(out, 'Provide a temporary screenshot directory');
  const scenarios = { web: webTrip, peek: desktopTrip, candy: s => candy(s, false), cancel: s => candy(s, true) };
  assert.ok(Object.hasOwn(scenarios, mode), 'Choose web, peek, candy or cancel');
  const report = await withHome({ out, python: values.python }, async session => {
    if (values.record) {
      assert.ok(mode === 'peek' || mode === 'candy', 'Record the full interactive route');
      session.recording = true;
      const close = session.page.locator('#react-chat-window-root').getByRole('button', {
        name: /^关闭(聊天窗口|聊天框|对话框|窗口)?$/,
      });
      if (await close.count() === 1 && await close.isVisible()) await close.click();
      await enter(session, mode === 'peek' ? 9 : 10, 'replay');
      await record(session, scenarios[mode], 30);
    } else await scenarios[mode](session);
    await session.page.locator(layer).waitFor({ state: 'detached' });
    const { state } = await progress(session.page);
    assert.deepEqual(state.completedRounds, []);
    assert.deepEqual(state.skippedRounds, []);
  });
  console.log(JSON.stringify({ mode, ok: report.ok, failures: report.failures, chatSends: report.chatSends, capture: report.capture, views: report.views }));
}

if (require.main === module) main().catch(error => {
  console.error(error.stack);
  process.exitCode = 1;
});
