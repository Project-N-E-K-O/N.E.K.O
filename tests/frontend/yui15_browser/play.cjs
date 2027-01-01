'use strict';

const assert = require('node:assert/strict');
const { parseArgs } = require('node:util');
const { withHome, progress } = require('./session.cjs');
const { button, enter } = require('./check.cjs');
const { record } = require('./record.cjs');

const surface = '#react-chat-window-root[data-yui15-practice] [data-yui15-step]';
const guideStep = step => '#yui15-guide[data-step="' + step + '"]';

async function press(locator, ms = 1550, timeout = 25000) {
  await locator.waitFor({ state: 'visible', timeout });
  await locator.page().waitForTimeout(ms);
  await locator.click({ timeout: 4500 });
}

// The mouth and forehead are live mesh anchors. Hover first, then verify the
// rendered ring still covers the pointer and that the app saw the approach.
async function aimAtAvatar(page, ring, step) {
  let sample;
  for (let i = 0; i < 3; i++) {
    const box = await ring.boundingBox();
    assert(box && box.width && box.height, 'Missing avatar target for ' + step);
    const x = Math.round(box.x + box.width / 2), y = Math.round(box.y + box.height / 2);
    await page.mouse.move(x, y, { steps: i ? 2 : 12 });
    sample = await ring.evaluate(async (el, point) => {
      // The practice layer updates the guide on its next animation frame.
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(point.x, point.y);
      const distance = Math.hypot(point.x - r.left - r.width / 2, point.y - r.top - r.height / 2);
      return {
        canvas: hit === window.live2dManager?.pixi_app?.view,
        near: el.classList.contains('is-near'),
        inside: r.width > 0 && r.height > 0 && distance <= Math.min(r.width, r.height) / 2,
        x: point.x, y: point.y, hit: hit?.id || hit?.tagName
      };
    }, { x, y });
    if (sample.canvas && sample.near && sample.inside) return;
  }
  assert.fail('Avatar target moved or was covered before ' + step + ' ' + JSON.stringify(sample));
}

async function avatarTool({ page, report }, feeding) {
  const chat = page.locator(surface);
  await page.locator(guideStep(feeding ? 'plus' : 'toolMenu')).waitFor({ timeout: 25000 });
  await press(chat.locator('.composer-tool-btn--props'));
  await page.locator(guideStep(feeding ? 'sugar' : 'paw')).waitFor({ timeout: 20000 });
  await press(chat.locator(feeding ? '[data-avatar-tool-id="lollipop"]' : '[data-avatar-tool-id="fist"]'));
  const ring = page.locator('.yui15-d01-ring');
  await ring.waitFor({ state: 'visible' });
  const steps = feeding ? ['eat', 'lastBite', 'drop'] : ['againPet', 'pawDrop'];
  for (const step of steps) {
    await page.waitForTimeout(step === steps[0] ? 1600 : 1050);
    await aimAtAvatar(page, ring, step);
    await page.mouse.down();
    await page.mouse.up();
    await page.locator(guideStep(step)).waitFor({ timeout: 2000 });
  }
  report[feeding ? 'bites' : 'pats'] = steps.length;
  await press(chat.locator('.composer-tool-btn--props'));
}

// Check what the Web player can read, independently of how the lesson decides
// between a chat cue and a subtitle. Keep only clip ids and visibility counts.
async function opening({ page, report }) {
  const first = require('../../../static/tutorial/yui15/dialogue/' + report.locale + '.json')['1-101'];
  await page.locator(guideStep('intro')).waitFor({ state: 'visible' });
  return page.evaluateHandle(greeting => {
    const guide = document.getElementById('yui15-guide');
    const chat = document.getElementById('react-chat-window-root');
    const visible = el => !!el?.checkVisibility({opacityProperty:true, visibilityProperty:true}) &&
      el.getClientRects().length > 0;
    const state = { introBar:false, greeting:false, duplicate:0, lines:[] };
    let frame;
    function sample() {
      const line = guide.dataset.line;
      if (line || guide.dataset.step === 'intro') {
        const bar = [...chat.querySelectorAll('.compact-chat-surface-frame,textarea.composer-input')]
          .some(el => visible(el) && el.getBoundingClientRect().width > 112);
        if (guide.dataset.step === 'intro' && bar && chat.querySelector('[data-yui15-step]')) state.introBar = true;
        if (line && line !== state.lines.at(-1)) state.lines.push(line);
        const caption = guide.querySelector('.y15-caption');
        if (line && bar && visible(caption) && caption.textContent.trim()) state.duplicate++;
        if (line === '1-101' && !state.greeting) {
          const cue = '.compact-chat-capsule-text,[data-message-id="yui-guide-practice-cue"]';
          state.greeting = [...chat.querySelectorAll(cue), caption].some(el =>
            visible(el) && greeting.some(text => el.textContent.includes(text)));
        }
      }
      frame = requestAnimationFrame(sample);
    }
    sample();
    return () => { cancelAnimationFrame(frame); return state; };
  }, [first.text, ...first.cues.map(c => c[1])].filter(Boolean));
}

async function onDayOne(session, branch) {
  const { page, report, screenshot } = session;
  const chat = page.locator(surface);
  await page.locator(guideStep('send')).waitFor({ timeout: 25000 });
  await press(chat.locator('.send-button-circle'));
  await avatarTool(session, true);
  await page.locator(guideStep('choice')).waitFor({ timeout: 25000 });
  const choice = chat.locator('.composer-galgame-option').nth(branch);
  await choice.waitFor();
  await screenshot('reply');
  await press(choice, 2450);
  await page.locator(guideStep('zoom')).waitFor({ timeout: 30000 });
  await page.waitForTimeout(1700);
  const before = await page.evaluate(() => {
    const model = window.live2dManager.currentModel;
    const rect = model.getBounds();
    return { x: rect.x + rect.width / 2, y: rect.y + rect.height * .36, scale: model.scale.x };
  });
  await page.mouse.move(before.x, before.y, { steps: 14 });
  const [write] = await Promise.all([
    page.waitForResponse(r => r.url() === session.origin + '/api/config/preferences' &&
      r.request().method() === 'POST' && r.ok()),
    page.mouse.wheel(0, 125),
  ]);
  await write.finished();
  await page.waitForFunction(s => window.live2dManager.currentModel.scale.x < s, before.scale);
  report.zoom = [before.scale, await page.evaluate(() => window.live2dManager.currentModel.scale.x)];
  const saved = await page.request.get(session.origin + '/api/config/preferences');
  const layout = (await saved.json()).find(entry => entry.model_path.endsWith('yui-lolita.model3.json'));
  assert(layout && layout.scale.x < before.scale, 'Missing wheel save on disposable profile');
  report.zoom.push(layout.scale.x);
}

async function onDayTwo(session, branch) {
  const { page } = session;
  await press(page.locator(guideStep('readRules') + ' [data-yui15-action="next"]'), 2500);
  await avatarTool(session, false);
  await page.locator(guideStep('inspireFull')).waitFor({ timeout: 25000 });
  await press(page.locator(surface + ' .composer-galgame-btn'));
  await page.locator(guideStep('choice')).waitFor();
  await press(page.locator(surface + ' .composer-galgame-option').nth(branch), 2400);
}

async function onDayFour({ page, report }, branch) {
  const steps = {
    lock: '#live2d-lock-icon', unlock: '#live2d-lock-icon',
    rest: '#live2d-btn-goodbye', kitty: '#live2d-btn-return',
  };
  for (const [step, selector] of Object.entries(steps)) {
    await page.locator(guideStep(step)).waitFor({ timeout: 20000 });
    await press(page.locator(selector));
    (report.actions ||= []).push(step);
  }
  await press(page.locator(surface + ' .composer-galgame-option').nth(branch));
  await page.waitForFunction(() => {
    const key = document.getElementById('yui15-guide')?.dataset.step;
    return ['charging', 'offer'].includes(key) || document.querySelector('[data-yui15-action="finish"]');
  }, null, { timeout: 22000 });
  const step = await page.locator('#yui15-guide').getAttribute('data-step');
  if (step === 'charging') await press(page.locator(button('next')), 2300);
  if (step === 'offer') {
    await press(page.locator('#live2d-btn-social'));
    await page.locator(guideStep('closeSocial')).waitFor({ timeout: 30000 });
    await press(page.locator('#live2d-btn-social'));
  }
}

async function onDayTwelve({ page, screenshot }, branch) {
  const chat = page.locator(surface);
  await press(chat.locator('.send-button-circle'), 1100);
  await page.locator(guideStep('confirm')).waitFor();
  await press(chat.locator('.composer-galgame-option').first(), 1200);
  await page.locator(guideStep('choice')).waitFor();
  await screenshot('reply');
  await press(chat.locator('.composer-galgame-option').nth(branch), 1200);
}

async function onDayThirteen({ page, report, screenshot }, branch) {
  const chat = page.locator(surface);
  await chat.waitFor({ state: 'visible', timeout: 30000 });
  await press(page.locator('#exportConversationButton'));
  const count = chat.locator('.compact-export-history-count');
  await count.waitFor({ state: 'visible' });
  assert.equal((await count.innerText()).trim(), '0/2');
  await press(chat.locator('.compact-export-history-control').first());
  assert.equal((await count.innerText()).trim(), '2/2');
  await press(chat.locator('.compact-export-history-export'));
  await chat.locator('.compact-export-preview-region').waitFor({ state: 'visible', timeout: 4000 });
  report.previewMessages = 2;
  await screenshot('preview');
  await press(page.locator('[data-yui15-choice="' + (branch ? 'both' : 'count') + '"]'), 2600);
  await page.locator('.yui15-d13-clock[datetime="18:00:00"]').waitFor({ state: 'visible', timeout: 25000 });
  await screenshot('six');
}

async function onFinale({ page, report, screenshot }, branch) {
  const frame = await page.locator('#neko-encounter iframe').elementHandle({ timeout: 30000 });
  const stage = await frame.contentFrame();
  await press(stage.locator('#begin'), 1400, 35000);
  await stage.waitForFunction(() => window.candy?.state?.().want === 'answer', null, { timeout: 90000 });
  const chat = stage.childFrames().find(child => !child.isDetached());
  assert(chat, 'Missing chat in the theater');
  const choice = chat.locator('.composer-galgame-option').nth(branch);
  await choice.waitFor({ state: 'visible' });
  await screenshot('curtain-choice');
  await press(choice, 1800);
  await stage.waitForFunction(() => window.candy?.state?.().finishedStory, null, { timeout: 90000 });
  const state = await stage.evaluate(() => window.candy.state());
  assert.equal(state.answer, branch ? 'two' : 'one');
  report.finaleAnswer = state.answer;
  await screenshot('curtain');
  await press(stage.locator('#carry'), 1300);
  await page.locator('#neko-encounter').waitFor({ state: 'detached' });
  await page.locator('#react-chat-window-root textarea.composer-input:enabled').waitFor({ state: 'visible' });
  await screenshot('home');
}

const scenarios = {
  1: onDayOne, 2: onDayTwo, 4: onDayFour, 12: onDayTwelve, 13: onDayThirteen, 15: onFinale,
};

async function play(session, day, branch) {
  const { page, screenshot } = session;
  const first = day === 1 && await opening(session);
  if (day !== 15) await press(page.locator(button('start')), 2750);
  await scenarios[day](session, branch);
  if (day !== 15) {
    await page.locator(button('finish')).waitFor({ state: 'visible', timeout: 30000 });
    if (first) {
      const state = session.report.dayOne = await first.evaluate(stop => stop());
      await first.dispose();
      assert(state.introBar, 'Expected an expanded chat bar while waiting to start');
      assert(state.greeting, 'The greeting was not readable during 101');
      assert.equal(state.duplicate, 0, 'Subtitle doubled the visible chat bar');
      assert.deepEqual(state.lines, ['1-101','1-102','1-103','1-104','1-112',branch ? '1-109' : '1-108']);
    }
    await screenshot('outro');
    await press(page.locator(button('finish')), 3200);
  }
  await page.waitForFunction(day => window.__yui15BrowserEvents.some(event =>
    event.event === 'tutorial-completed' && event.day === day), day);
  assert.equal(await page.locator('[data-yui15-practice]').count(), 0);
}

async function main() {
  const { values } = parseArgs({ options: {
    out: { type: 'string' }, day: { type: 'string' }, mode: { type: 'string', default: 'replay' },
    portrait: { type: 'boolean' }, record: { type: 'boolean' }, alt: { type: 'boolean' }, fps: { type: 'string', default: '30' },
    python: { type: 'string' }, locale: { type: 'string', default: 'zh-CN' },
  } });
  const day = Number(values.day);
  assert(values.out && scenarios[day] && ['auto', 'replay', 'menu'].includes(values.mode));
  const manual = values.mode !== 'auto';
  assert(manual || day === 1);
  const result = await withHome({ ...values, manual }, async session => {
    if (values.portrait) await session.page.waitForTimeout(4200);
    const before = await progress(session.page);
    await enter(session, day, values.mode);
    const run = () => play(session, day, values.alt ? 1 : 0);
    if (values.record) await record(session, run, Number(values.fps));
    else await run();
    if (day === 1 && values.record) assert.deepEqual(session.report.capture.clips, session.report.dayOne.lines);
    await session.page.evaluate(() => window.NekoSevenDayTutorialState.flush());
    const after = await progress(session.page);
    if (manual) {
      assert.deepEqual(after.state.completedRounds, before.state.completedRounds);
      assert.deepEqual(after.state.skippedRounds, before.state.skippedRounds);
      if (values.mode === 'replay') assert.deepEqual(after, before);
    } else assert.deepEqual(after.state.completedRounds, [1]);
    assert.deepEqual(session.report.failures, [], 'Browser requested an unavailable resource');
  });
  console.log(JSON.stringify({ day, errors: result.errors, failures: result.failures, capture: result.capture }));
}

if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
module.exports = { onFinale, play, press };
