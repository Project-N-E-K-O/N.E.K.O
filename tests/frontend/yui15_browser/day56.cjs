'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { progress, withHome } = require('./session.cjs');
const { enter, button } = require('./check.cjs');
const { record } = require('./record.cjs');

async function step(session, name, selector, target = session.page) {
  const { page, report } = session;
  const guide = page.locator('#yui15-guide[data-step="' + name + '"]');
  await guide.waitFor({ state: 'visible', timeout: 24000 });
  const control = target.locator(selector);
  await control.waitFor({ state: 'visible', timeout: 10000 });
  if (target !== page) await target.locator('[data-yui15-relay] .click-guide-highlight.is-visible').waitFor();
  await control.click({ trial: true, timeout: 6000 });
  if (session.recording) await target.waitForTimeout(['power', 'plugins', 'choice', 'pickExpression'].includes(name) ? 2050 : 1650);
  if (name === 'modelSettings' || name === 'pickExpression') {
    // A scrolled-out row can have a nonempty rectangle behind another control.
    // The cue should point at the option that will actually receive this click.
    await target.waitForFunction(sel => {
      const row = document.querySelector(sel);
      const ring = document.querySelector('[data-yui15-relay] .click-guide-highlight.is-visible');
      if (!row || !ring) return false;
      const r = row.getBoundingClientRect(), h = ring.getBoundingClientRect();
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      return x >= h.left && x <= h.right && y >= h.top && y <= h.bottom &&
        row.contains(document.elementFromPoint(x, y));
    }, selector, { timeout: 3200 });
  }
  (report.controls ||= []).push(name);
  await control.click({ timeout: 6000 });
  return guide;
}

async function water(session, alt) {
  const { context, page, screenshot } = session;
  await step(session, 'star', '#live2d-btn-settings');
  await step(session, 'power', '.nk-quick .nk-quick__power-go');
  await step(session, 'fold', '#live2d-btn-settings');
  await step(session, 'plugins', button('next'));
  assert.equal(context.pages().length, 1, 'The practice must leave the plugin console closed');
  const practice = '.yui15-d06-practice ';
  await step(session, 'sill', practice + '.nkm-star');
  await page.locator(practice + '.nkm[data-state="open"] .nkh-row').waitFor();
  const task = page.locator(practice + '.nkh-row');
  assert.equal(await task.count(), 1);
  assert.equal(await task.locator('.nkh-title').innerText(), session.copy.labels.task);
  await page.locator('#yui15-guide[data-step="stop"]').waitFor({ timeout: 20000 });
  const cursor = page.locator('#yui15-guide .click-guide-highlight.is-visible .click-guide-ghost-cursor');
  await cursor.waitFor({ state: 'visible' });
  const [buttonBox, pawBox] = await Promise.all([
    task.locator('.nkh-stop').boundingBox(), cursor.boundingBox(),
  ]);
  assert(buttonBox && pawBox);
  const x = buttonBox.x + buttonBox.width / 2, y = buttonBox.y + buttonBox.height / 2;
  assert(x < pawBox.x || x > pawBox.x + pawBox.width || y < pawBox.y || y > pawBox.y + pawBox.height,
    'The tutorial pointer must leave the stop icon visible');
  await screenshot('practice');
  await step(session, 'stop', practice + '.nkh-row .nkh-stop');
  await page.locator('.yui15-d06-practice').waitFor({ state: 'detached' });
  await step(session, 'choice', '[data-yui15-choice="' + (alt ? 'toast' : 'report') + '"]');
}

async function dragon(session, alt) {
  const { context, page, report, out, origin } = session;
  // host.py supplies the roster, model path and matching character UID. Give
  // the synthetic character a local cover so every request must succeed.
  const face = '/api/characters/catgirl/' + encodeURIComponent('林悠怡') + '/card-face';
  await context.route(url => url.origin === origin && url.pathname === face, route =>
    route.request().method() === 'GET'
      ? route.fulfill({ path: path.resolve(__dirname, '../../../static/assets/wardrobe/yui-lolita.webp') })
      : route.fallback());
  await step(session, 'star', '#live2d-btn-settings');
  await step(session, 'settings', '#live2d-menu-all-settings');
  await step(session, 'character', '#neko-settings-window [data-nk-nav="character"]');
  const [model] = await Promise.all([
    context.waitForEvent('page', { timeout: 10000 }),
    step(session, 'model', '#neko-settings-window .nk-set__card:has([data-i18n="avatarMenu.settings.character.modelHint"])'),
  ]);
  try {
    await model.waitForURL(url => ['/model_manager', '/l2d'].includes(url.pathname));
    await session.focusWindow?.(model);
    // The wide wardrobe opens on the skin cards. Use the highlighted cat
    // button to reach the preview, leaving the emotion mappings untouched.
    const settings = '.salon-tools button[data-view="settings"]';
    await model.locator('#sidebar.mode-live2d[data-salon="looks"]').waitFor();
    assert.equal(await model.locator('#expression-select-btn').isVisible(), false);
    await step(session, 'modelSettings', settings, model);
    await model.waitForFunction(sel =>
      document.querySelector(sel)?.getAttribute('aria-pressed') === 'true' &&
      document.querySelector('#sidebar.mode-live2d[data-salon="settings"] #expression-select-btn')?.getClientRects().length &&
      !!window.live2dManager?.getCurrentModel?.()?.internalModel?.coreModel, settings);
    await step(session, 'chooseExpr', '#expression-select-btn', model);
    await step(session, 'pickExpression', '#expression-dropdown [data-value$="xxy.exp3.json"]', model);
    assert.match(await model.locator('#expression-select').inputValue(), /xxy\.exp3\.json$/);
    // Read the stock expression on actual Cubism frames, before the engine
    // restores saved parameters. The status text alone isn't a preview.
    await model.evaluate(() => {
      const internal = window.live2dManager.getCurrentModel().internalModel;
      const core = internal.coreModel;
      const parameter = name => {
        const index = core.getParameterIndex(name);
        if (index < 0 || index >= core.getParameterCount()) throw Error('Missing Cubism parameter ' + name);
        return () => core.getParameterValueByIndex(index);
      };
      const star = parameter('Param68'), lid = parameter('ParamEyeLOpen');
      let previewed = false;
      const frame = () => {
        const playing = Boolean(window._expressionPreviewRestoreTimer);
        if (playing) previewed = true;
        window.__yuiEyes = { star: star(), lid: lid(), playing, restored: previewed && !playing };
      };
      internal.on('beforeModelUpdate', frame);
      window.__yuiUnwatch = () => internal.off('beforeModelUpdate', frame);
    });
    await step(session, 'play', '#play-expression-btn', model);
    await model.waitForFunction(() => window._expressionPreviewRestoreTimer &&
      window.__yuiEyes?.playing && window.__yuiEyes.star > .75 && window.__yuiEyes.lid > .65, null, { timeout: 4500 });
    report.playing = await model.evaluate(() => window.__yuiEyes);
    await model.screenshot({ path: path.join(out, 'stars.png') });
    await model.waitForFunction(() => !window._expressionPreviewRestoreTimer && window.__yuiEyes.restored && window.__yuiEyes.star < .1,
      null, { timeout: 7500 });
    report.restored = await model.evaluate(() => { window.__yuiUnwatch(); return window.__yuiEyes; });
    await step(session, 'revert', '#backToMainBtn', model);
    await page.bringToFront();
    await session.focusWindow?.(page);
    await step(session, 'back', '#neko-settings-window .nk-winbtn--close');
    await step(session, 'choice', '[data-yui15-choice="' + (alt ? 'reject' : 'lend') + '"]');
  } catch (error) {
    if (!model.isClosed()) await model.screenshot({ path: path.join(out, 'model-failure.png') });
    throw error;
  }
}

async function run(session, day, alt, recording, portrait) {
  session.recording = recording;
  if (portrait) await session.page.waitForTimeout(4200);
  const { page, report, context } = session;
  const before = await progress(page);
  const forbidden = [];
  context.on('request', request => {
    const pathname = new URL(request.url()).pathname;
    if (request.method() !== 'GET' && /^\/api\/(agent|plugins?|tasks?|characters|live2d|model)\//.test(pathname)) forbidden.push(pathname);
  });
  await enter(session, day, 'replay');
  session.copy = require('../../../static/tutorial/yui15/lessons/0' + day + '/' + report.locale + '.json');
  const exercise = async () => {
    // The recorder holds the opening frame for another 650 ms.
    if (recording) await page.waitForTimeout(1500);
    await page.locator(button('start')).click();
    if (day === 6) await water(session, alt);
    else await dragon(session, alt);
    const finish = page.locator(button('finish'));
    await finish.waitFor({ state: 'visible', timeout: 30000 });
    if (recording) await page.waitForTimeout(2100);
    await finish.click();
    await page.waitForFunction(day => window.__yui15BrowserEvents.some(e =>
      e.event === 'tutorial-completed' && e.day === day && e.replay), day);
  };
  if (recording) await record(session, exercise, 30);
  else await exercise();
  await page.evaluate(() => window.NekoSevenDayTutorialState.flush());
  assert.deepEqual(await progress(page), before);
  assert.equal(await page.locator('.yui15-d05-gem,.yui15-d06-practice,.yui15-d06-mug').count(), 0);
  assert.deepEqual(forbidden, []);
  assert.deepEqual(report.failures, [], 'Browser requested an unavailable resource');
  report.branch = alt ? 'B' : 'A';
}

async function main() {
  const { values } = parseArgs({ options: {
    day: { type: 'string' }, out: { type: 'string' }, alt: { type: 'boolean' },
    record: { type: 'boolean' }, portrait: { type: 'boolean' },
    locale: { type: 'string', default: 'zh-CN' }, python: { type: 'string' },
  } });
  assert(values.out && ['5', '6'].includes(values.day));
  // Select the same offline model fixture as Electron. Manual replay keeps
  // the calendar untouched, including when both branches run independently.
  const previous = process.env.YUI15_NATURAL_DAY;
  if (values.day === '5') process.env.YUI15_NATURAL_DAY = '5';
  try {
    const result = await withHome({ ...values, manual: true }, session =>
      run(session, Number(values.day), values.alt, values.record, values.portrait));
    console.log(JSON.stringify({ day: values.day, controls: result.controls, failures: result.failures,
      ok: result.ok, capture: result.capture }));
  } finally {
    if (previous === undefined) delete process.env.YUI15_NATURAL_DAY;
    else process.env.YUI15_NATURAL_DAY = previous;
  }
}

if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
