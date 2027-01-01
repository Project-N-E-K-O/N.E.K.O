'use strict';

// Run from the checkout with QA_PYTHON configured. Each process starts on a
// new synthetic day. Never call any tutorial start, replay or progress setter.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { withHome, progress } = require('./session.cjs');

const days = Array.from({ length: 15 }, (_, index) => index + 1);

async function waitForState(page, test) {
  const deadline = Date.now() + 9000;
  while (Date.now() < deadline) {
    const snapshot = await progress(page);
    if (test(snapshot.state)) return snapshot;
    await page.waitForTimeout(100);
  }
  throw Error('The browser did not persist the expected calendar progress');
}

async function verify({ page, screenshot, report }, day) {
  const earlier = days.slice(0, day - 1);
  const start = day === 15 ? 'yui15-finale-started' : 'tutorial-started';
  const localDate = offset => page.evaluate(offset => {
    const now = new Date();
    now.setDate(now.getDate() + offset);
    return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'),
      String(now.getDate()).padStart(2, '0')].join('-');
  }, offset);
  const today = await localDate(0);
  report.calendarDay = day;
  report.localDate = today;
  await page.waitForFunction(() => window.__yui15BrowserEvents.length > 0 ||
    window.__NEKO_TUTORIAL_STARTUP_SETTLED__ === true, null, { timeout: 30000 });
  const started = await page.evaluate(() => window.__yui15BrowserEvents);
  assert.deepEqual(started.map(({ event, day, replay, source }) => [event, day, replay, source]),
    [[start, day, false, 'auto']], 'Expected one natural start for this date');
  const opened = await waitForState(page, state => state.lastAutoShownRound === day);
  report.reserved = opened;
  assert.equal(opened.state.firstSeenDate, await localDate(1 - day));
  assert.equal(opened.state.lastAutoShownDate, today);
  assert.equal(opened.state.autoStopped, false);
  assert.deepEqual(opened.state.completedRounds, earlier);
  assert.deepEqual(opened.state.skippedRounds, []);
  assert(!opened.state.manualResetRound && !opened.state.resetHistory?.length);
  if (day === 15) {
    const stage = page.frameLocator('#neko-encounter iframe');
    const begin = stage.locator('#begin:enabled');
    await begin.waitFor({ state: 'visible', timeout: 40000 });
    await screenshot('natural');
    await begin.click();
    const player = await page.locator('#neko-encounter iframe').elementHandle();
    const frame = await player.contentFrame();
    await frame.waitForFunction(() => window.candy?.state?.().voice === 1501, null, { timeout: 15000 });
    report.openingVoice = await frame.evaluate(() => window.candy.state().voice);
    await screenshot('on-stage');
    await page.locator('#neko-encounter .encounter-close').click();
  } else {
    const guide = page.locator('#yui15-guide[data-day="' + day + '"]');
    await guide.locator('[data-yui15-action="start"]').waitFor({ state: 'visible' });
    await screenshot('natural');
    await guide.locator('[data-yui15-action="skip"]').click();
    await guide.locator('[data-yui15-action="skip-day"]').click();
  }
  await page.waitForFunction(() => !window.isInTutorial && !window.NekoYui15Schedule.active &&
    window.__yui15BrowserEvents.length >= 2);
  report.firstVisit = await page.evaluate(() => window.__yui15BrowserEvents);
  assert.deepEqual(report.firstVisit.map(e => [e.event, e.day, e.replay, e.source]),
    [[start, day, false, 'auto'], ['tutorial-skipped', day, false, 'auto']]);
  const settled = await waitForState(page, state => state.skippedRounds.includes(day));
  report.settled = settled;
  assert.deepEqual(settled.state.completedRounds, earlier);
  assert.deepEqual(settled.state.skippedRounds, [day]);
  assert.equal(settled.state.lastAutoShownDate, today);
  assert.equal(settled.state.lastAutoShownRound, day);
  assert.equal(settled.state.autoStopped, false);
  assert.equal(settled.state.lastEndState.outcome, 'skip');

  // Reload the same page with the same in-memory profile. Wait for the
  // ordinary startup decision, not just for the absence of a modal.
  // The greeting consumer deletes the last release payload. Observe its
  // public event directly and leave all application state untouched.
  await page.addInitScript(() => {
    window.addEventListener('neko:startup-greeting-release', ({ detail }) => {
      if (detail?.released) window.__calendarReleaseReason = detail.reason;
    }, { passive: true });
  });
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 45000 });
  await page.waitForFunction(() => window.live2dManager?.currentModel?.internalModel &&
    window.appState?.socket?.readyState === 1 && window.NekoYui15Schedule &&
    (window.__NEKO_TUTORIAL_STARTUP_SETTLED__ || window.__yui15BrowserEvents.length),
  null, { timeout: 35000 });
  // Also observe once the actor is present, past the usual initial fade.
  await page.waitForFunction(() => window.live2dManager?._isModelReadyForInteraction &&
    window.live2dManager.currentModel?.worldAlpha > .9 && performance.now() >= 4500);
  report.observedAfterReloadMs = await page.evaluate(() => Math.round(performance.now()));
  report.reload = await page.evaluate(() => ({
    events: window.__yui15BrowserEvents,
    release: window.__calendarReleaseReason,
    active: window.NekoYui15Schedule.active,
    guide: !!document.querySelector('#yui15-guide, #neko-encounter'),
  }));
  await screenshot('same-day');
  assert.deepEqual(report.reload, {
    events: [], release: 'no-avatar-floating-round', active: false, guide: false,
  });
  assert.deepEqual(await progress(page), settled, 'A second launch mutated the calendar');
  assert.deepEqual(report.failures, []);
}

async function main() {
  const { values: { out, day } } = parseArgs({ options: { out: { type: 'string' }, day: { type: 'string' } } });
  assert(out && (!day || days.includes(Number(day))), 'Pass --out DIR [--day 1..15]');
  const previous = process.env.YUI15_NATURAL_DAY;
  const results = [];
  try {
    for (const n of day ? [Number(day)] : days) {
      const dir = path.join(out, String(n).padStart(2, '0'));
      process.env.YUI15_NATURAL_DAY = String(n);
      try {
        const report = await withHome({ out: dir, manual: false }, session => verify(session, n));
        results.push({ day: n, ok: report.ok, firstVisit: report.firstVisit, reload: report.reload });
      } catch (error) {
        results.push({ day: n, ok: false, error: error.message });
        process.exitCode = 1;
      }
      console.log(JSON.stringify(results.at(-1)));
      if (!day) fs.writeFileSync(path.join(out, 'summary.json'), JSON.stringify(results, null, 2) + '\n');
    }
  } finally {
    if (previous === undefined) delete process.env.YUI15_NATURAL_DAY;
    else process.env.YUI15_NATURAL_DAY = previous;
  }
}

if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
