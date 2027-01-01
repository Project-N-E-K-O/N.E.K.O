'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { progress, withHome } = require('./session.cjs');
const { enter, button } = require('./check.cjs');
const { record } = require('./record.cjs');
const { press } = require('./play.cjs');

async function game(session, quiet, recording) {
  const { page, report, screenshot } = session;
  const step = key => page.locator('#yui15-guide[data-step="' + key + '"]').waitFor({ timeout: 25000 });
  const controls = report.controls = [];
  const click = async (key, selector) => {
    await step(key);
    const target = page.locator(selector);
    if (recording) await press(target, 1650);
    else await target.click({ timeout: 7000 });
    controls.push(key);
  };

  // The fixture grants no permissions. Also reject unexpected requests before
  // they can reach the browser's device implementation or OS permission UI.
  await page.evaluate(() => {
    window.__d3Devices = [];
    window.__d3Spoken = [];
    for (const method of ['getUserMedia', 'getDisplayMedia', 'enumerateDevices']) {
      Object.defineProperty(navigator.mediaDevices, method, { configurable: true, value: async () => {
        window.__d3Devices.push(method);
        throw new Error('Device access during lesson');
      } });
    }
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (...args) {
      const clip = /\/yui15\/[^/]+\/1-(3\d\d)\.mp3/.exec(this.src);
      if (clip) this.addEventListener('playing', () => window.__d3Spoken.push(Number(clip[1])), { once: true });
      return play.apply(this, args);
    };
  });
  const snapshot = () => page.evaluate(() => {
    const store = window.NekoSettingsStore;
    return ['proactiveChatEnabled', 'proactiveChatInterval', 'proactiveVisionEnabled']
      .map(key => store.get(key));
  });
  const settings = await snapshot();
  // The recorder includes 650 ms before this exercise starts.
  if (recording) await press(page.locator(button('start')), 1350);
  else await page.locator(button('start')).click();
  const arrow = '.live2d-trigger-btn:has(.live2d-trigger-icon-mic)';
  await click('mic', arrow);
  const rows = page.locator('#live2d-popup-mic [data-neko-mic-main-action]');
  await rows.first().waitFor({ state: 'visible' });
  assert.deepEqual(await rows.evaluateAll(nodes => nodes.map(n => [n.dataset.nekoMicMainAction, n.disabled])),
    [['screen', true], ['device', true], ['speaker-device', true]]);
  await rows.first().hover();
  await screenshot('mic');
  await click('closeMic', arrow);
  await rows.first().waitFor({ state: 'hidden' });
  await click('star', '#live2d-btn-settings');
  await page.locator('.nk-quick [id$="-toggle-proactive-chat"]').waitFor();
  await click('settings', '.nk-quick [id$="-menu-all-settings"]');
  const pane = page.locator('#neko-settings-window');
  await pane.locator('[data-nk-nav="chat"][aria-current="page"]').waitFor();
  for (const [key, selector] of [
    ['few', '[role="radio"]:has([data-i18n="avatarMenu.settings.chat.freqLow"])'],
    ['topics', '.nk-topics'],
  ]) {
    await step(key);
    await pane.locator(selector).waitFor({ state: 'visible', timeout: 2000 });
    await page.waitForTimeout(recording ? 1750 : 350);
    await screenshot(key);
    controls.push(key);
  }
  await click('back', '#neko-settings-window .nk-titlebar .nk-winbtn--close');
  const choices = page.locator('#react-chat-window-root[data-yui15-practice] .composer-galgame-option');
  await choices.first().waitFor({ timeout: 24000 });
  assert.equal(await choices.count(), 2);
  await screenshot('choice');
  const choice = choices.nth(quiet ? 1 : 0);
  const finish = page.locator(button('finish'));
  if (recording) {
    await press(choice, 2050);
    await press(finish, 2350);
  } else {
    await choice.click();
    await finish.click({ timeout: 25000 });
  }
  await page.waitForFunction(() => window.__yui15BrowserEvents.some(e =>
    e.event === 'tutorial-completed' && e.day === 3 && e.replay));
  report.devices = await page.evaluate(() => window.__d3Devices);
  report.spoken = await page.evaluate(() => window.__d3Spoken);
  report.branch = quiet ? 'B' : 'A';
  assert.deepEqual(report.devices, []);
  assert.deepEqual(report.spoken, [309, 302, 303, 304, 305, 306, ...(quiet ? [] : [307, 308])]);
  assert.deepEqual(await snapshot(), settings);
}

async function main() {
  const { values } = parseArgs({ options: {
    out: { type: 'string' }, alt: { type: 'boolean' }, locale: { type: 'string', default: 'zh-CN' },
    python: { type: 'string' }, record: { type: 'boolean' }
  } });
  assert(values.out);
  const result = await withHome({ ...values, out: path.resolve(values.out), manual: true }, async session => {
    const before = await progress(session.page);
    await enter(session, 3, 'replay');
    const exercise = () => game(session, values.alt, values.record);
    if (values.record) await record(session, exercise, 30);
    else await exercise();
    await session.page.evaluate(() => window.NekoSevenDayTutorialState.flush());
    assert.deepEqual(await progress(session.page), before);
    assert.deepEqual(session.report.failures, [], 'Unavailable lesson resource');
  });
  console.log(JSON.stringify({ controls: result.controls, devices: result.devices, spoken: result.spoken, ok: result.ok }));
}

if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
