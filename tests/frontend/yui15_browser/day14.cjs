'use strict';

const assert = require('node:assert/strict');
const { parseArgs } = require('node:util');
const { withHome, progress } = require('./session.cjs');
const { button, enter } = require('./check.cjs');
const { record } = require('./record.cjs');
const { press } = require('./play.cjs');

const choice = id => '[data-yui15-choice="' + id + '"]';
const step = id => '#yui15-guide[data-step="' + id + '"]';

// Pen coordinates on the game's native 800 × 600 board. The long first
// stroke outlines two ears. Once turned over, they are the tails of a pair
// of fish swimming towards each other. All marks pass through the real pen.
async function sketch(page, canvas) {
  const area = await canvas.boundingBox();
  assert(area && area.width > 300 && area.height > 225);
  const move = ([x,y], steps = 1) => page.mouse.move(
    area.x + x * area.width / 800, area.y + y * area.height / 600, {steps});
  async function stroke(points) {
    await move(points[0], 5);
    await page.mouse.down();
    try {
      for (let i = 1; i < points.length; i++) {
        const [x, y] = points[i], [px, py] = points[i - 1];
        await move(points[i], Math.max(1, Math.ceil(Math.hypot(x - px, y - py) / 13)));
      }
    } finally {
      await page.mouse.up();
    }
    await page.waitForTimeout(95);
  }
  await stroke([[218,245],[185,226],[160,199],[145,167],[138,130],[138,103],
    [180,111],[214,125],[252,152],[275,182],[328,172],[391,168],[466,175],[521,185],
    [543,155],[579,128],[617,111],[658,105],[655,143],[644,181],[623,216],[580,244]]);
  const body = [[218,245],[181,254],[143,274],[117,303],[102,339],[101,378],
    [113,411],[139,441],[177,463],[218,475],[259,476],[303,467],[344,448],
    [373,425],[356,390],[331,362],[311,327],[296,290],[279,247],
    [302,225],[317,199],[322,175]];
  const details = [
    [[301,393],[302,385],[310,381],[318,384],[321,391],[316,399],[309,401],[301,393],[315,391],[307,388],[310,395]],
    [[240,367],[235,384],[234,400],[240,422],[252,435]],
    [[143,286],[116,258],[109,278],[111,311]],
    [[361,436],[348,435],[339,430]],
  ];
  for (const flip of [false,true]) {
    for (const path of [body, ...details]) {
      await stroke(flip ? path.map(([x,y]) => [800 - x, y + 2]) : path);
    }
  }
}

async function play({page, report, screenshot}) {
  const lines = report.lines = [];
  async function line(id) {
    const guide = page.locator('#yui15-guide[data-line="2-' + id + '"]');
    await guide.waitFor({state:'visible', timeout:25000});
    lines.push({id, ms:await page.evaluate(() => performance.now())});
  }
  await press(page.locator(button('start')), 2800);
  await line(1404);
  await press(page.locator(choice('draw')), 2700);
  await page.locator(step('draw')).waitFor();
  const game = page.frameLocator('iframe.yui15-d14-board');
  const canvas = game.locator('#user-canvas');
  const done = game.locator('#done-button');
  assert.equal(await canvas.getAttribute('data-practice-state'), 'ready');
  assert(await done.isDisabled());
  assert.equal(await game.locator('#tutorial-start-button,#chat-form,#side-pane').count(), 0);
  await page.waitForTimeout(2100);
  await Promise.all([sketch(page, canvas), line(1405)]);
  await page.locator(step('done')).waitFor();
  assert.equal(await canvas.getAttribute('data-practice-state'), 'drawn');
  assert(await done.isEnabled());
  await screenshot('pen');
  await press(done, 1600);
  await line(1401);
  await page.locator('iframe.yui15-d14-board').waitFor({state:'detached'});
  const sheet = page.locator('figure.yui15-d14-sheet');
  await sheet.waitFor();
  await page.locator(step('choice')).waitFor({timeout:18000});
  await screenshot('first-guess');
  await press(page.locator(choice('tails')), 3100);
  await line(1402);
  await page.locator('.yui15-d14-turn').waitFor();
  await page.waitForTimeout(1530);
  report.flip = await sheet.locator('canvas').evaluate(board => {
    const matrix = new DOMMatrix(getComputedStyle(board).transform);
    return [Math.round(matrix.a), Math.round(matrix.d)];
  });
  assert.deepEqual(report.flip, [-1,-1]);
  await screenshot('turned');
  await page.locator('.yui15-d14-keepsake').waitFor();
  await page.waitForTimeout(1450);
  await screenshot('keepsake');
  await page.locator(button('finish')).waitFor({state:'visible', timeout:20000});
  await screenshot('outro');
  await press(page.locator(button('finish')), 4600);
  await page.waitForFunction(() => window.__yui15BrowserEvents.some(e =>
    e.day === 14 && e.event === 'tutorial-completed' && e.replay));
  assert.equal(await page.locator('.yui15-d14-sheet,.yui15-d14-board,#yui15-guide').count(),0);
  assert.deepEqual(lines.map(x => x.id), [1404,1405,1401,1402]);
}

async function main() {
  const {values} = parseArgs({options:{
    out:{type:'string'}, python:{type:'string'}, locale:{type:'string', default:'zh-CN'},
    record:{type:'boolean'},
  }});
  assert(values.out);
  const result = await withHome({...values, manual:true, portrait:true}, async session => {
    const {page, context, report} = session;
    await page.waitForTimeout(4200);
    const before = await progress(page);
    report.boardRequests = [];
    context.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname === '/drawing_guess_demo' || url.pathname.startsWith('/static/game/')
          || url.pathname.startsWith('/api/game/')) {
        report.boardRequests.push([request.method(),url.pathname,
          url.pathname === '/drawing_guess_demo' ? url.searchParams.get('yui15_practice') : null]);
      }
    });
    await enter(session, 14, 'replay');
    if (values.record) await record(session, play, 30);
    else await play(session);
    await page.evaluate(() => window.NekoSevenDayTutorialState.flush());
    assert.deepEqual(await progress(page), before);
    assert.deepEqual(report.boardRequests, [
      ['GET','/drawing_guess_demo','1'],
      ['GET','/static/game/games/drawing_guess/drawing-guess.js',null],
    ]);
    assert.deepEqual(report.failures, []);
    assert.equal(context.pages().length,1);
    report.replayProgressUnchanged = true;
  });
  console.log(JSON.stringify({day:14, lines:result.lines, capture:result.capture, requests:result.boardRequests}));
}

if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
