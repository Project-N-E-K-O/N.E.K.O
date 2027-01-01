'use strict';

// Real home, cross-window memory UI and React composer. Only a disposable
// read-only memory and its source are supplied by the test.
const assert = require('node:assert/strict');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { withHome, progress } = require('./session.cjs');
const { enter, button } = require('./check.cjs');
const { record } = require('./record.cjs');

const chat = '#react-chat-window-root[data-yui15-practice] [data-yui15-step]';
const step = name => '#yui15-guide[data-step="' + name + '"]';
const sample = { id: 'candy', kind: 'persona', entity: 'user', strength: 4, text: '你爱吃草莓糖' };
const quote = '给悠怡买的草莓糖';

async function candyFixture({ context, origin, report }) {
  const character = '林悠怡';
  const overview = '/api/memory/overview/' + character;
  const lineage = '/api/memory/lineage/' + character;
  // The profile page discovers its selectable characters from the recent
  // file catalogue, even when no chat history is present.
  const files = {
    '/api/memory/recent_files': { files: ['recent_' + character + '.json'] },
    '/api/memory/recent_file': { content: '[]', fingerprint: 'practice', identity_token: 'demo' },
    '/api/characters/card-metas': { metas: { [character]: { origin: 'self' } } },
    ['/api/memory/star_map/' + character]: { success: true, clusters: [], points: [] },
  };
  report.memory = { overview: 0, lineage: 0 };
  await context.route(url => url.origin === origin && [overview, lineage, ...Object.keys(files)].includes(decodeURIComponent(url.pathname)), route => {
    const req = route.request();
    if (req.method() !== 'GET') return route.abort();
    const url = new URL(req.url());
    const pathname = decodeURIComponent(url.pathname);
    if (Object.hasOwn(files, pathname)) return route.fulfill({ json: files[pathname] });
    if (pathname === overview) {
      report.memory.overview++;
      return route.fulfill({ json: {
        success: true, character_name: character,
        imprint: { stats: { companion_days: 11, total_messages: 1, facts_total: 1,
          imprint_persona_count: 1, confirmed_reflections_count: 0 } },
        memories: { groups: { about_you: [sample], relationship: [], growth: [] } },
      } });
    }
    if (url.searchParams.get('entry_id') !== sample.id || url.searchParams.get('kind') !== sample.kind)
      return route.abort();
    report.memory.lineage++;
    return route.fulfill({ json: {
      success: true, target: sample, steps: { conversations: [{ role: 'human', text: quote }], facts: [], reflections: [] },
    } });
  });
}

async function press(session, key, locator, ms = 1550) {
  const { page, report } = session;
  await locator.waitFor({ state: 'visible', timeout: 26000 });
  // Move off the previous button before the next row appears. This also
  // respects the compact composer's guard against an accidental repeat tap.
  if (locator.page() === page && !['quick','memory'].includes(key)) await page.mouse.move(525, 465, { steps: 8 });
  await locator.page().waitForTimeout(ms);
  await locator.click({ timeout: 5500 });
  report.controls.push(key);
}

async function choose(session, key, index, expected) {
  const { page, screenshot } = session;
  await page.locator(step(key)).waitFor({ timeout: 22000 });
  const option = page.locator(chat + ' .composer-galgame-option').nth(index);
  await option.waitFor();
  assert((await option.innerText()).includes(expected));
  await screenshot(key);
  await press(session, key, option, 1750);
}

async function candy(session, copy) {
  const { page, context, origin, report, out } = session;
  await page.locator(step('quick')).waitFor({ timeout: 20000 });
  const point = await page.evaluate(() => {
    const r = window.live2dManager.currentModel.getBounds();
    return [r.x + r.width / 2, r.y + r.height / 3];
  });
  await page.mouse.move(...point);
  await press(session, 'quick', page.locator('#live2d-btn-settings'), 1550);
  const [memory] = await Promise.all([
    context.waitForEvent('page'),
    press(session, 'memory', page.locator('#live2d-menu-memory'), 1550),
  ]);
  const shot = name => memory.screenshot({ path: path.join(out, name + '.png') });
  const click = async (key, selector) => {
    await page.locator(step(key)).waitFor({ timeout: 12000 });
    await memory.locator('[data-yui15-relay] .click-guide-highlight.is-visible').waitFor({ timeout: 5000 });
    await press(session, key, memory.locator(selector), key === 'sourceClose' ? 3300 : 1750);
  };
  try {
    await memory.waitForURL(url => url.origin === origin && url.pathname === '/memory_browser');
    await session.focusWindow?.(memory);
    await click('profile', '#memory-tab-profile');
    await memory.locator('#memory-tab-profile[aria-selected=true]').waitFor();
    const about = '#memory-panel-profile [data-profile-toc="about_you"]';
    await memory.locator(about).waitFor({ timeout: 6500 });
    if (await memory.locator(about).getAttribute('aria-current') !== 'true') await click('aboutYou', about);
    await memory.locator(about + '[aria-current=true]').waitFor();
    const row = '#memory-panel-profile .profile-item[data-entry-key]';
    await memory.locator(row + ' .profile-row[role=button]').waitFor();
    assert.equal(await memory.locator(row).count(), 1);
    await click('impression', row + ' .profile-row[role=button]');
    await click('why', row + '.is-current [data-profile-focus$=":why"]');
    const source = memory.locator('#memory-lineage-drawer:not([hidden]) .lineage-words');
    await source.waitFor();
    assert.equal(await source.innerText(), quote);
    assert(report.memory.overview && report.memory.lineage);
    await memory.waitForTimeout(600); // Let the real drawer finish sliding in.
    await shot('source');
    await click('sourceClose', '#memory-lineage-drawer-close');
    await memory.locator('#memory-lineage-drawer').waitFor({ state: 'hidden' });
    await click('back', 'button.close-page-btn');
    await page.bringToFront();
    await session.focusWindow?.(page);
    await page.locator(step('candy')).waitFor();
    await page.locator('#live2d-menu-memory').waitFor({ state: 'hidden', timeout: 2500 });
  } catch (error) {
    if (!memory.isClosed()) await shot('memory-failure').catch(() => {});
    throw error;
  }
  await press(session, 'candy', page.locator(step('candy') + ' [data-yui15-action=next]'));
  await choose(session, 'choice', 0, copy.labels.one);
  await press(session, 'correction', page.locator(step('correction') + ' [data-yui15-action=next]'));
}

async function packing(session, copy) {
  const { page, screenshot } = session;
  await page.locator(step('send')).waitFor({ timeout: 23000 });
  const input = page.locator(chat + ' textarea.composer-input');
  await input.waitFor();
  assert.equal(await input.inputValue(), copy.draft);
  await screenshot('send');
  await press(session, 'send', page.locator(chat + ' .send-button-circle'), 2200);
  await choose(session, 'confirm', 0, copy.labels.yes);
  await choose(session, 'choice', 1, copy.labels.two);
}

async function lesson(session, day) {
  const { page, screenshot, report } = session;
  const copy = require('../../../static/tutorial/yui15/lessons/' + day + '/' + report.locale + '.json');
  await press(session, 'start', page.locator(button('start')), 2750);
  if (day === 11) await candy(session, copy);
  else await packing(session, copy);
  await page.locator(button('finish')).waitFor({ timeout: 25000 });
  await screenshot('outro');
  await press(session, 'finish', page.locator(button('finish')), 3200);
  await page.waitForFunction(day => window.__yui15BrowserEvents.some(e =>
    e.event === 'tutorial-completed' && e.day === day && e.replay), day);
  assert.equal(await page.locator('[data-yui15-practice],.yui15-d11-candy,.yui15-d12-bag').count(), 0);
}

async function main() {
  const { values } = parseArgs({ options: {
    out: { type: 'string' }, day: { type: 'string' }, record: { type: 'boolean' },
    portrait: { type: 'boolean' }, python: { type: 'string' }, locale: { type: 'string', default: 'zh-CN' },
  } });
  const day = Number(values.day);
  assert(values.out && [11, 12].includes(day));
  const result = await withHome({ ...values, manual: true }, async session => {
    const { page, context, report } = session;
    report.controls = [];
    report.unexpectedWrites = [];
    context.on('request', req => {
      const p = new URL(req.url()).pathname;
      if (req.method() !== 'GET' && /^\/api\/(?:memory|agent|tasks?|work)\//.test(p)) report.unexpectedWrites.push(p);
    });
    if (values.portrait) await page.waitForTimeout(4200);
    if (day === 11) await candyFixture(session);
    const before = await progress(page);
    await enter(session, day, 'replay');
    if (values.record) {
      await record(session, () => lesson(session, day), 30);
      assert.deepEqual(report.capture.clips, day === 11 ? ['2-1104', '2-1105', '2-1101', '2-1102'] : ['2-1204', '2-1201', '2-1205', '2-1203']);
    } else await lesson(session, day);
    await page.evaluate(() => window.NekoSevenDayTutorialState.flush());
    assert.deepEqual(await progress(page), before);
    assert.deepEqual(report.unexpectedWrites, []);
    assert.deepEqual(report.failures, []);
  });
  console.log(JSON.stringify({ day, controls: result.controls, memory: result.memory, capture: result.capture, ok: result.ok }));
}

if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
