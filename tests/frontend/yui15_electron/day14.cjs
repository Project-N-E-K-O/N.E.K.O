'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');

// Only the local practice iframe is used. Real input traverses the Pet
// renderer and the iframe boundary, including the game's trusted Done check.
module.exports = async function drawFish({ pet, chat, pointer, out, wait, evaluate, hover, delay, day }) {
  assert.equal(day, 14);
  const step = key => wait(pet, key, k => document.getElementById('yui15-guide')?.dataset.step === k, key);
  const action = name => '#yui15-guide [data-yui15-action="' + name + '"]';
  const choice = name => '#yui15-guide [data-yui15-choice="' + name + '"]';
  const snap = async name => fs.writeFileSync(path.join(out, name + '.png'),
    (await pet.webContents.capturePage()).toPNG());
  const send = (type, { x, y }, down = false) => {
    pointer.at(pet, x, y);
    pet.webContents.sendInputEvent({ type, x, y, button: 'left', clickCount: 1,
      modifiers: down ? ['leftButtonDown'] : [] });
  };
  async function approach(pt, label) {
    await hover(pet, pt.x, pt.y, label);
    assert.equal(pointer.ignored(pet), false, 'Window ignored ' + label);
  }
  const center = (selector, inner = false) => wait(pet, selector, async (selector, inner) => {
    const frame = inner && document.querySelector('iframe.yui15-d14-board');
    const doc = frame ? frame.contentDocument : document;
    const el = doc.querySelector(selector);
    if (!el || el.disabled || !el.getClientRects().length) return;
    // The localized panel is placed on the next frame after a new step.
    const before = el.getBoundingClientRect();
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const r = el.getBoundingClientRect();
    if (before.x !== r.x || before.y !== r.y || before.width !== r.width || before.height !== r.height) return;
    const u = Math.round(r.left + r.width / 2), v = Math.round(r.top + r.height / 2);
    if (!el.contains(doc.elementFromPoint(u, v))) return;
    if (!frame) return { x: u, y: v };
    const outer = frame.getBoundingClientRect();
    const x = Math.round(outer.left + frame.clientLeft + u), y = Math.round(outer.top + frame.clientTop + v);
    if (document.elementFromPoint(x, y) === frame) return { x, y, width: r.width, height: r.height };
  }, selector, inner);
  async function press(selector, inner = false) {
    const p = await center(selector, inner);
    await approach(p, selector);
    send('mouseDown', p);
    await delay(75);
    send('mouseUp', p);
    await delay(170);
  }
  const ink = saved => evaluate(pet, saved => {
    const canvas = saved ? document.querySelector('.yui15-d14-sheet canvas')
      : document.querySelector('iframe.yui15-d14-board').contentDocument.querySelector('#user-canvas');
    const { width, height } = canvas;
    const pixels = canvas.getContext('2d').getImageData(0, 0, width, height).data;
    let count = 0, sumX = 0, sumY = 0;
    for (let i = 3; i < pixels.length; i += 4) {
      if (!pixels[i]) continue;
      ++count;
      sumX += (i >> 2) % width;
      sumY += Math.floor((i >> 2) / width);
    }
    return { width, height, count, sumX, sumY };
  }, saved);
  await step('intro');
  await press(action('start'));
  await step('start');
  await press(choice('draw'));
  await step('draw');
  const box = await center('#user-canvas', true);
  await snap('board');
  const stroke = async points => {
    const xy = ([x, y]) => ({
      x: Math.round(box.x + (x - .5) * box.width),
      y: Math.round(box.y + (y - .5) * box.height),
    });
    const first = xy(points[0]);
    await approach(first, 'draw stroke');
    send('mouseDown', first);
    let p = first;
    for (const item of points.slice(1)) {
      p = xy(item);
      send('mouseMove', p, true);
      await delay(35);
    }
    send('mouseUp', p);
    await delay(240);
  };
  assert.equal((await ink(false)).count, 0);
  await stroke([[.15,.5],[.25,.37],[.42,.31],[.56,.34],[.73,.5],[.57,.65],[.41,.69],[.25,.62],[.15,.5]]);
  const body = await ink(false);
  assert.ok(body.count > 50);
  await step('done');
  await stroke([[.3,.4],[.35,.5],[.3,.6]]);
  assert.ok((await ink(false)).count > body.count);
  await press('#undo-tool', true);
  assert.deepEqual(await ink(false), body);
  await stroke([[.73,.5],[.87,.32],[.84,.5],[.87,.68],[.73,.5]]);
  await stroke([[.28,.46],[.30,.44],[.32,.46],[.30,.48],[.28,.46]]);
  const drawing = await ink(false);
  assert.ok(drawing.count > body.count);
  await snap('drawn');
  await press('#done-button', true);
  await step('choice');
  assert.deepEqual(await ink(true), drawing, 'Expected the user drawing on the story sheet');
  await snap('story');
  await press(choice('tails'));
  await wait(pet, 'paper turned', () => !!document.querySelector('.yui15-d14-turn'));
  await delay(1300);
  await snap('turned');
  await step('outro');
  await press(action('finish'));
  await wait(pet, 'drawing closed', () => !document.querySelector('#yui15-guide,iframe.yui15-d14-board'));
  assert.equal(await evaluate(chat, () => !!document.querySelector('[data-yui15-practice]')), false);
  pointer.resetPoint();
  return { drawing, undo: true, paperMatches: true, complete: true };
};
