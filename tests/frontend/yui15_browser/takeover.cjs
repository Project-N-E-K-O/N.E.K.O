'use strict';

// Launch a real theater session while the tutorial is showing a practice draft.
// The numeric session and the unsent ordinary message are both local fixtures.
const assert = require('node:assert/strict');
const { parseArgs } = require('node:util');
const { withHome, progress } = require('./session.cjs');
const { button, enter } = require('./check.cjs');

const sessionId = 'draft-rehearsal-session';
const story = 'draft-rehearsal-story';
const seed = {
  ok: true, story_title: '纸飞机', participants: { player_name: '小林', catgirl_name: '林悠怡' },
  story_intro: { background: '桌边', player_identity: '折纸的人', catgirl_identity: '裁判' },
  scene: { id: 'mainline_01', chapter: '第一章', summary: '试飞。', terminal: false,
    ending: null, node_turn_count: 0, min_turns: 1 },
  suggested_inputs: ['折好', '拿过来'],
  session: {
    session_id: sessionId, story_package_id: story, revision: 0, lifecycle_revision: 0, status: 'active',
    opening_performance: { scene_narration: '纸飞机飞过了桌子。', performance: '好远！', suggested_inputs: [] },
    performance_history: [],
  },
};

async function verify(session) {
  const { page, report, screenshot } = session;
  const ordinary = '还没发的纸飞机';
  const requests = [];
  await page.route('**/api/theater-numeric/**', route => {
    const path = new URL(route.request().url()).pathname;
    requests.push(path);
    return route.fulfill({json: path.endsWith('/' + sessionId) ? seed : {ok:true, audio_queued:false}});
  });
  await page.evaluate(async () => {
    localStorage.setItem('neko.galCurtain.enabled', 'off');
    await window.reactChatWindowHost.openWindow();
  });
  const draft = page.locator('#react-chat-window-root textarea.composer-input');
  await draft.fill(ordinary);
  await screenshot('before');
  const before = await progress(page);
  await enter(session, 1, 'replay');
  await page.waitForSelector('[data-yui15-practice] [data-yui15-step]');
  assert(await page.locator(button('start')).isVisible());
  await page.locator(button('start')).click();
  await page.waitForSelector('#yui15-guide[data-step="send"]');
  await page.waitForSelector('#react-chat-window-overlay[data-yui15-action="send"] .send-button-circle');
  const rehearsal = await draft.inputValue();
  assert(rehearsal && rehearsal !== ordinary);
  await screenshot('practice');
  await page.evaluate(({sessionId, story}) => window.postMessage({
    schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
    launch_id: 'draft-qa', launch_action: 'start', story_id: story, session_id: sessionId, revision: 0,
  }, location.origin), {sessionId, story});
  await page.waitForFunction(() => window.nekoTheaterRuntime.isActive() &&
    !window.NekoYui15.active && !window.isInTutorial &&
    !document.querySelector('[data-yui15-practice], [data-yui15-step]'));
  await page.waitForFunction(() => ['performing', 'awaiting_player'].includes(window.nekoTheaterRuntime.getState().phase));
  assert.equal(await page.evaluate(() => window.nekoTheaterRuntime.getState().ordinaryDraftRestore?.text), ordinary);
  await screenshot('theater');
  await page.evaluate(() => window.nekoTheaterRuntime.clear('end'));
  await page.waitForFunction(text =>
    document.querySelector('#react-chat-window-root textarea.composer-input')?.value === text, ordinary);
  await screenshot('after');
  assert.equal(await draft.inputValue(), ordinary);
  assert.deepEqual(await progress(page), before);
  assert(requests.some(path => path.endsWith('/' + sessionId)));
  assert(!requests.some(path => path.endsWith('/input')));
  assert.equal(report.chatSends, 0);
  assert.deepEqual(report.failures, []);
}

// The opening preview is passive. A hidden or folded window must stay that
// way unless the player chooses an exercise requiring the real composer.
async function passive(session, state) {
  const { page, screenshot, report } = session;
  const before = await progress(page);
  const folded = state === 'minimized';
  const check = async () => {
    await page.waitForFunction(folded => folded
      ? window.reactChatWindowHost.getChatSurfaceMode() === 'minimized'
      : document.getElementById('react-chat-window-overlay').hidden, folded);
    assert.equal(await page.locator('[data-yui15-practice],[data-yui15-step]').count(), 0);
  };
  if (state === 'close-intro') {
    await enter(session, 1, 'replay');
    await page.waitForSelector('[data-yui15-practice] [data-yui15-step]');
  }
  await page.locator(folded ? '#reactChatWindowMinimizeButton' : '#reactChatWindowCloseButton').click();
  await check();
  if (state !== 'close-intro') await enter(session, 1, 'replay');
  await page.waitForTimeout(1250);
  await check();
  await page.locator(button('start')).click();
  const caption = page.locator('#yui15-guide[data-line="1-101"] .y15-caption');
  await caption.waitFor({state:'visible'});
  assert((await caption.innerText()).trim());
  await check();
  await screenshot('greeting');
  await page.locator(button('skip')).click();
  await page.locator(button('later')).click();
  await page.waitForFunction(() => !window.NekoYui15Schedule.active);
  await check();
  await page.evaluate(() => window.NekoSevenDayTutorialState.flush());
  assert.deepEqual(await progress(page), before);
  report.passive = state;
  assert.deepEqual(report.failures, []);
}

async function main() {
  const { values } = parseArgs({ options: {
    out:{type:'string'}, python:{type:'string'}, state:{type:'string', default:'draft'},
  } });
  assert(values.out, 'Pass --out DIR');
  assert(['draft', 'closed', 'minimized', 'close-intro'].includes(values.state));
  await withHome(values, values.state === 'draft' ? verify : session => passive(session, values.state));
  console.log('Preserved Web chat state and tutorial progress for ' + values.state);
}
if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
