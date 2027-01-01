'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { progress, withHome } = require('./session.cjs');

const days = Array.from({ length: 15 }, (_, index) => index + 1);
const dateButton = day => '#memory-guide-days [data-tutorial-day="' + day + '"]';
const button = action => '#yui15-guide [data-yui15-action="' + action + '"]';

async function openCatalog({ page, context, report, screenshot, out }) {
  // Move onto the actual model so the regular floating controls can appear.
  const [x, y] = await page.evaluate(() => {
    const rect = window.live2dManager.currentModel.getBounds();
    return [rect.x + rect.width / 2, rect.y + rect.height / 3];
  });
  await page.mouse.move(x, y);
  await page.locator('#live2d-btn-settings').click();
  const tile = page.locator('#live2d-menu-memory');
  await tile.waitFor({ state: 'visible' });
  await screenshot('quick-menu');
  const [memory] = await Promise.all([context.waitForEvent('page'), tile.click()]);
  memory.setDefaultTimeout(12000);
  await memory.waitForURL('**/memory_browser*');
  await memory.locator('#memory-guide-trigger').click();
  await memory.locator('#memory-guide-week-toggle').click();
  await memory.locator(dateButton(15)).waitFor({ state: 'visible' });
  const buttons = memory.locator('#memory-guide-days [data-tutorial-day]');
  report.catalog = await buttons.evaluateAll(nodes => nodes.map(el => ({
    day: Number(el.dataset.tutorialDay), label: el.getAttribute('aria-label'),
    enabled: !el.disabled && !el.closest('[inert]') && el.getClientRects().length > 0,
  })));
  assert.deepEqual(report.catalog.map(row => row.day), days);
  assert(report.catalog.every(row => row.enabled && row.label));
  await memory.screenshot({ path: path.join(out, 'catalog.png') });
  return memory;
}

async function queueReplay(session, day) {
  const memory = await openCatalog(session);
  const [response] = await Promise.all([
    memory.waitForResponse(res => res.url().endsWith('/api/click-guide/state') && res.request().method() === 'POST'),
    memory.locator(dateButton(day)).click(),
  ]);
  assert(response.ok(), 'Failed to sync the guide selection');
  const queued = await progress(session.page);
  assert.equal(queued.state.manualResetRound, day);
  assert.equal(queued.state.resetHistory.at(-1).source, 'yui15_replay');
  session.report.requestedDay = day;
  await memory.close();
  await session.page.bringToFront();
}

async function enter(session, day, mode) {
  const { page, report, screenshot } = session;
  if (mode === 'menu') {
    await queueReplay(session, day);
    await page.reload({ waitUntil: 'domcontentloaded' });
  }
  if (mode === 'replay') {
    await page.waitForFunction(() => window.NekoYui15?.run && window.NekoYui15Schedule &&
      window.universalTutorialManager && !window.NekoYui15Schedule.active);
    await page.evaluate(day => { void window.NekoYui15Schedule.replay(day); }, day);
  }
  const replay = mode !== 'auto';
  await page.waitForFunction(({ day, replay }) => window.__yui15BrowserEvents.some(event =>
    event.day === day && event.replay === replay && event.source === (replay ? 'manual' : 'auto') &&
    event.event === (day === 15 ? 'yui15-finale-started' : 'tutorial-started')),
  { day, replay }, { timeout: 25000 });
  if (day === 15) {
    await page.frameLocator('#neko-encounter iframe').locator('#begin:enabled')
      .waitFor({ state: 'visible', timeout: 45000 });
  } else {
    await page.locator('#yui15-guide[data-day="' + day + '"]').waitFor({ state: 'visible' });
    await page.locator(button('start')).waitFor({ state: 'visible' });
  }
  await page.evaluate(() => window.NekoSevenDayTutorialState.flush());
  await screenshot('intro-' + day);
  (report.opened ||= []).push(day);
}

async function check(session, mode, selected) {
  const { page, report } = session;
  await page.locator('#react-chat-window-root > *').first().waitFor({ state: 'attached' });
  if (mode === 'catalog') {
    await queueReplay(session, selected[0]);
    return;
  }
  const before = await progress(page);
  for (const day of selected) {
    await enter(session, day, mode);
    if (mode !== 'replay') {
      if (mode === 'menu') assert.equal((await progress(page)).state.manualResetRound, null);
      return;
    }
    await page.evaluate(() => window.NekoYui15Schedule.cancel());
    await page.waitForFunction(() => !window.NekoYui15Schedule.active && !window.isInTutorial);
    assert.deepEqual(await progress(page), before, 'Replay changed natural progress');
  }
  report.replayProgressUnchanged = true;
}

async function main() {
  const { values } = parseArgs({ options: {
    mode: { type: 'string', default: 'auto' }, out: { type: 'string' }, day: { type: 'string' },
    python: { type: 'string' }, locale: { type: 'string', default: 'zh-CN' },
  } });
  const { mode, day, out, locale, python } = values;
  assert(out && ['auto', 'replay', 'catalog', 'menu'].includes(mode),
    'Use --out DIR --mode auto|replay|catalog|menu [--day N]');
  const selected = !day && mode === 'replay' ? days : [Number(day || 1)];
  assert(selected.every(day => days.includes(day)) && (mode !== 'auto' || selected[0] === 1));
  const result = await withHome({ out, manual: mode !== 'auto', python, locale }, async session => {
    await check(session, mode, selected);
    assert.deepEqual(session.report.failures, [], 'Missing assets or fixture routes');
  });
  console.log(JSON.stringify({ mode, entered: result.opened, requested: result.requestedDay, failures: result.failures }));
}

if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });

module.exports = { button, enter, openCatalog };
