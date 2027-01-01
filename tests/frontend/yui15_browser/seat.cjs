'use strict';

// Record only the hand-off from the first automatic home lesson. Run via
// node tests/frontend/yui15_browser/seat.cjs --out <fresh folder> --python <project interpreter>
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { withHome, progress } = require('./session.cjs');
const { button, enter } = require('./check.cjs');
const { play } = require('./play.cjs');
const { record } = require('./record.cjs');
const labels = require('../../../static/tutorial/icebreaker/locales/zh-CN.json');
const dialogue = require('../../../static/tutorial/yui15/dialogue/zh-CN.json');
const phrases = ['（我把', '棒棒糖', '悄悄', '别在', '你左耳朵', '后面）'];
const hiding = phrases.join('');
const first = [labels['seat.yes'], labels['seat.no']];
const places = [labels['seat.cushion'], labels['seat.ear']];

async function installFixture({context, origin, report, page}, initial) {
  const calls = report.icebreaker = [];
  // Keep the production chat host, player and user input. The completed
  // icebreaker can request optional suggested replies. This fixture has none.
  report.suggestionRequests = 0;
  await context.route(origin + '/api/galgame/options', async intercepted => {
    report.suggestionRequests++;
    await intercepted.fulfill({json:{options:[]}});
  });
  await context.route(origin + '/api/icebreaker/**', async intercepted => {
    const req = intercepted.request();
    const path = new URL(req.url()).pathname.replace('/api/icebreaker/', '');
    if (req.method() !== 'POST') return intercepted.fallback();
    const body = req.postDataJSON();
    const entry = {path};
    if (path === 'context') {
      entry.role = body.role;
      entry.line = body.event?.voice_key;
      if (entry.role === 'user') entry.matchesChoice = body.text === first[initial];
      if (entry.role === 'assistant') entry.matchesClip = body.text === dialogue[entry.line]?.text;
    }
    if (path === 'choice') entry.choice = body.choice;
    if (path === 'route/end') {
      entry.reason = body.reason;
      entry.waited = await page.evaluate(() => !!window.newUserIcebreaker.getActiveSession() &&
        !window.NekoYui15.seatActive && !window.NekoNewUserIcebreakerState.hasCompletedDay(1) &&
        window.reactChatWindowHost.captureSwitchSnapshot().choicePrompt?.seatStage === 'waiting');
    }
    calls.push(entry);
    // Only the local semantic stub receives a typed hiding place. Never
    // forward it to the conversation context or the persistent choice pool.
    if (path === 'free-text/interpret' && body.node_id === 'seat-1604' && body.user_text === hiding) {
      return intercepted.fulfill({json:{
        ok:true, action:'choose', choice:'B', topic_state:'on_topic', reply:'',
      }});
    }
    const serialized = JSON.stringify(body);
    if (['route/start', 'choice', 'context', 'route/end'].includes(path) &&
        ![hiding, ...places].some(text => serialized.includes(text))) {
      return intercepted.fulfill({json: {ok: true}});
    }
    return intercepted.fulfill({status: 400, json: {ok: false}});
  });
}

function visibleCandy(spot) {
  const image = document.querySelector('body > img.y15-seat-candy');
  if (!image || image.hidden || image.dataset.spot !== spot || !image.naturalWidth ||
      Number(getComputedStyle(image).opacity) < .5) return false;
  const box = image.getBoundingClientRect();
  return box.width > 0 && box.height > 0 && box.bottom > 0 && box.top < innerHeight &&
    box.left < innerWidth && box.right > 0;
}

// The native blink loop can overwrite a pose after beforeModelUpdate.
// Observe exactly what Cubism receives and never write an eye parameter.
function watchEyes() {
  const core = window.live2dManager.currentModel.internalModel.coreModel;
  const model = core.getModel();
  const left = model.parameters.ids.indexOf('ParamEyeLOpen');
  const right = model.parameters.ids.indexOf('ParamEyeROpen');
  if (left < 0 || right < 0) throw Error('Missing native eye parameters');
  const counts = { frames:0, closed:0, peek:0, reclosed:0 };
  const own = Object.getOwnPropertyDescriptor(model, 'update');
  const update = model.update;
  function sample(...args) {
    const l = core.getParameterValueByIndex(left), r = core.getParameterValueByIndex(right);
    let pose;
    counts.frames++;
    if (l < .1 && r < .1) pose = counts.peek ? 'reclosed' : 'closed';
    else if (counts.closed && l < .1 && r > .16 && r < .6) pose = 'peek';
    if (pose && counts[pose]++ === 0) counts[pose + 'Ms'] = Math.round(performance.now());
    return update.apply(this, args);
  }
  model.update = sample;
  return () => {
    if (model.update === sample) {
      if (own) Object.defineProperty(model, 'update', own);
      else delete model.update;
    }
    return counts;
  };
}

async function seat(session, choice) {
  const { page, report, screenshot } = session;
  const cushion = choice === 'cushion';
  const initial = cushion ? 1 : 0;
  const route = ['0-1601', cushion ? '0-1603' : '0-1602', '0-1604', cushion ? '0-1605' : '0-1606'];
  const lines = route.map(id => dialogue[id].text);
  report.place = choice;
  await installFixture(session, initial);
  await enter(session, 1, 'auto');
  // The shared day-one exercise presses "finish" itself after a reading pause.
  // Observe the button in parallel, so that very click remains on the recording.
  const lesson = play(session, 1, 0);
  await Promise.race([
    page.locator(button('finish')).waitFor({state: 'visible', timeout: 120000}),
    lesson.then(() => assert.fail('Missed the final page of day one')),
  ]);

  const lifecycle = await page.evaluateHandle(lines => {
    const counters = { captions: [], cues: [], duplicates: 0, networkStarts: 0, submissions: 0 };
    // The pet owns the clip clock. The chat host receives the full message
    // once, then a segment for each cue. Waiting keeps the last segment.
    window.addEventListener('neko:yui15-seat-caption', e => {
      const message = e.detail?.message;
      if (message?.icebreaker?.source === 'new_user_icebreaker') {
        counters.captions.push(lines.indexOf(message.blocks[0].text));
      }
    });
    window.addEventListener('neko:yui15-seat-cue', e => {
      const {clip, index, waiting} = e.detail;
      if (index >= 0 && !waiting) counters.cues.push([clip, index]);
    });
    window.addEventListener('neko-compact-caption-update', e => {
      if (e.detail?.source === 'new_user_icebreaker') counters.duplicates++;
    });
    window.addEventListener('neko:icebreaker-free-text-submitted', () => counters.submissions++);
    window.addEventListener('neko-assistant-turn-start', e => {
      if (e.detail?.source === 'new_user_icebreaker') counters.networkStarts++;
    });
    return counters;
  }, lines);
  await record(session, async () => {
    await lesson;
    const tray = page.locator('#neko-day1-systray-intro-modal .neko-day1-systray-primary');
    await tray.waitFor({state: 'visible'});
    await page.waitForTimeout(2350);
    assert.equal(report.icebreaker.length, 0, 'The meeting must wait for tray dismissal');
    await tray.click();
    await page.waitForFunction(visibleCandy, 'offer', {timeout:18000});
    await page.locator('#neko-day1-systray-intro-modal').waitFor({state: 'detached'});

    const chat = page.locator('#react-chat-window-root');
    const choices = chat.locator('.composer-choice-option:visible');
    const option = choices.filter({hasText: first[initial]});
    await option.waitFor({state: 'visible', timeout: 18000});
    assert.deepEqual(await choices.allTextContents(), first);
    await page.waitForFunction(() => !window.NekoYui15.seatActive);
    await page.waitForTimeout(1250);
    await option.click();

    await choices.filter({hasText: places[0]}).waitFor({state: 'visible', timeout: 20000});
    assert.deepEqual(await choices.allTextContents(), places);
    const composer = chat.locator('textarea.composer-input:enabled:visible');
    await page.waitForFunction(() => !window.NekoYui15.seatActive);
    const write = chat.locator('.icebreaker-reply-hint button');
    await write.waitFor({state:'visible'});
    const eyes = await page.evaluateHandle(watchEyes);
    await page.waitForTimeout(400);
    if (cushion) {
      // Wait for the quiet-room peek when the player doesn't type.
      await page.waitForTimeout(5500);
    } else {
      await write.click();
      await page.waitForFunction(() => document.activeElement?.matches('textarea.composer-input'));
      for (const phrase of phrases) {
        await page.keyboard.insertText(phrase);
        await page.waitForTimeout(phrase === phrases[0] ? 1050 : 410);
      }
      assert.equal(await composer.inputValue(), hiding);
    }
    report.eyes = await eyes.evaluate(stop => stop());
    await eyes.dispose();
    if (cushion) await choices.filter({hasText: places[0]}).click();
    else await composer.press('Enter');
    await page.waitForFunction(visibleCandy, choice);

    await page.waitForFunction(() => !window.newUserIcebreaker.getActiveSession()
      && !window.NekoYui15.seatActive && window.NekoNewUserIcebreakerState.hasCompletedDay(1));
    await page.waitForFunction(() => !window.reactChatWindowHost.captureSwitchSnapshot().choicePrompt);
    await page.waitForFunction(() => !document.querySelector('#yui15-seat,.y15-seat-candy,.y15-nameplate'));
    await composer.waitFor({state: 'visible'});
    // Also verify the user-facing bubbles in full chat, not only host events.
    const visible = await chat.locator('[data-message-id^="icebreaker-assistant-"]:visible').allTextContents();
    assert.equal(visible.length, lines.length);
    for (const [i, text] of lines.entries()) assert.ok(visible[i].includes(text), 'full chat line ' + i);
    const messages = await page.evaluate(() => window.reactChatWindowHost.getState().messages
      .filter(m => m.id?.startsWith('icebreaker-')).map(m => m.blocks[0].text));
    assert.deepEqual(messages, [lines[0], first[initial], lines[1], lines[2], cushion ? places[0] : hiding, lines[3]]);
    assert.equal(await choices.count(), 0);
    assert.equal(await composer.inputValue(), '');
    await composer.click();
    await page.waitForTimeout(2100);
  }, 30);

  // Exercise the restored ordinary composer off camera, without sending.
  const ordinary = page.locator('#react-chat-window-root textarea.composer-input:enabled:visible');
  await ordinary.fill('回来了');
  assert.equal(await ordinary.inputValue(), '回来了');
  await ordinary.fill('');

  const calls = report.icebreaker;
  const count = path => calls.filter(call => call.path === path).length;
  for (const method of ['route/start','route/end','choice']) assert.equal(count(method), 1, method);
  assert.equal(count('free-text/interpret'), cushion ? 0 : 1);
  assert.equal(calls.find(call => call.path === 'choice').choice, cushion ? 'B' : 'A');
  const end = calls.find(call => call.path === 'route/end');
  assert.equal(end.reason, 'icebreaker_handoff');
  assert(end.waited, 'The final line and route receipt must precede ordinary chat');
  const user = calls.filter(call => call.role === 'user');
  assert.equal(user.length, 1);
  assert.equal(user[0].matchesChoice, true);
  const assistant = calls.filter(call => call.role === 'assistant');
  assert.deepEqual(assistant.map(call => call.line), route);
  assert(assistant.every(call => call.matchesClip));
  assert.deepEqual(report.capture.clips, route);
  report.lifecycle = await lifecycle.jsonValue();
  await lifecycle.dispose();
  assert.deepEqual(report.lifecycle, {
    captions: [0, 1, 2, 3], duplicates: 0, networkStarts: 0, submissions: cushion ? 0 : 1,
    cues: route.flatMap(id => dialogue[id].cues.map((_, i) => [Number(id.slice(2)), i])),
  });
  assert.equal(await page.locator('#avatar-reaction-bubble[data-phase="thinking"]:visible').count(), 0);
  const eyes = report.eyes;
  assert(eyes.closed >= 2 && eyes.peek >= 2 && eyes.reclosed >= 2 &&
    eyes.closed + eyes.reclosed > eyes.frames / 2, 'Expected a visible peek between two sustained closed poses');
  assert.equal(report.mouth.length, route.length);
  assert(report.mouth.every(row => row.enough), 'Expected movement on every spoken line');
  assert.deepEqual((await progress(page)).state.completedRounds, [1]);
  assert.deepEqual(report.failures, []);
  await screenshot('back-to-chat');
}

async function main() {
  const {values} = parseArgs({options: {
    out:{type:'string'}, python:{type:'string'}, choice:{type:'string', default:'ear'},
  }});
  assert(['ear','cushion'].includes(values.choice));
  assert(values.out && !fs.existsSync(path.join(values.out, 'chat.mp4')), 'Choose an unused output folder');
  const result = await withHome({...values, manual:false, locale:'zh-CN'}, session => seat(session, values.choice));
  console.log(JSON.stringify(result.capture));
}
if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
