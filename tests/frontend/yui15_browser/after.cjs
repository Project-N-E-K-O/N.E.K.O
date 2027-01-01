'use strict';

// node tests/frontend/yui15_browser/after.cjs --day 2 --route BAB --out DIR
// The real daily schedule, Finish button and React composer drive each path.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { once } = require('node:events');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const { parseArgs } = require('node:util');
const { chromium } = require('playwright');
const { play, press } = require('./play.cjs');
const { button } = require('./check.cjs');
const { progress } = require('./session.cjs');

const root = path.resolve(__dirname, '../../..');
const panel = '.composer-choice-slot[data-yui15-after][data-story-node]';
const editor = '#react-chat-window-root textarea.composer-input:enabled:visible';

// The automatic visit can mount a read-only practice surface for 1304/5.
// Wait for the actual export exercise before touching the chat header.
async function dayThirteen(page, screenshot, choice) {
  await press(page.locator(button('start')));
  const chat = page.locator('#react-chat-window-overlay[data-yui15-action="export"] [data-yui15-step]');
  await chat.waitFor({ state: 'visible', timeout: 30000 });
  await press(page.locator('#exportConversationButton'));
  const count = chat.locator('.compact-export-history-count');
  await count.waitFor({ state: 'visible' });
  assert.equal((await count.innerText()).trim(), '0/2');
  await press(chat.locator('.compact-export-history-control').first());
  assert.equal((await count.innerText()).trim(), '2/2');
  await press(chat.locator('.compact-export-history-export'));
  await page.locator('.compact-export-preview-region').waitFor({ state: 'visible' });
  await screenshot('preview');
  await press(page.locator('[data-yui15-choice="' + choice + '"]'));
  await page.locator('.yui15-d13-clock[datetime="18:00:00"]').waitFor({ state: 'visible', timeout: 25000 });
  await press(page.locator(button('finish')));
  await page.waitForFunction(() => window.__yui15BrowserEvents.some(e => e.event === 'tutorial-completed' && e.day === 13));
}

// Capture only fixture matches, trusted actions and node ids. The normal
// composer, the host events and the request receipts must agree at each turn.
function observeStory({ expectedLine, written, byNode, panel }) {
  const trace = window.__storyTrace = {
    mounted: [], clicks: [], choices: [], typed: [], keys: [], wrongSession: false, frames: {},
    turns: [], peakOpeningCount: 0, terminalOptions: 0, replyFrames: 0, afterAudio: 0, oldChrome: 0, badSlot: 0,
  };
  let session;
  function observe(type, accept) {
    window.addEventListener('neko:' + type, ({ detail: d }) => {
      if (!d?.sessionId?.startsWith('icebreaker-yui15-')) return;
      session ||= d.sessionId;
      if (session !== d.sessionId) trace.wrongSession = true;
      accept(d);
    });
  }
  observe('yui15-story-mounted', d => {
    trace.mounted.push([d.storyNode, d.ok]);
    if (d.ok) trace.turns.push([d.storyNode, d.turn]);
  });
  observe('icebreaker-choice-selected', d => trace.choices.push([d.storyNode, d.choice]));
  observe('icebreaker-free-text-submitted', d => trace.typed.push([d.storyNode, d.text === written]));
  window.addEventListener('click', event => {
    const button = event.target.closest?.('button.composer-choice-option[data-yui15-reply]');
    const slot = button?.closest(panel);
    if (slot && event.isTrusted) trace.clicks.push([slot.dataset.storyNode, 'AB'[Number(button.dataset.yui15Reply)]]);
  }, true);
  window.addEventListener('keydown', event => {
    const slot = document.querySelector(panel);
    if (slot && event.isTrusted && (event.key === 'Escape' || event.key === 'Enter')) {
      trace.keys.push([slot.dataset.storyNode, event.key]);
    }
  }, true);
  const resources = new PerformanceObserver(list => {
    for (const entry of list.getEntries()) if (entry.name.includes('/static/assets/tutorial/yui15/after/')) {
      trace.afterAudio++;
    }
  });
  resources.observe({ type: 'resource' });
  const clean = s => s.normalize('NFKC').replace(/\s+/gu, '');
  const mark = expectedLine && clean(expectedLine);
  const lines = Object.entries(byNode).map(([node, line]) => [node, clean(line)]);
  // Restrict line evidence to visible ordinary history. In this web test the
  // full chat window is the live React surface, where tutorial cues are separate from history.
  function visible(el) {
    return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && el.getClientRects().length;
  }
  const old = '.after-chat-heading, .after-chat-ideas, [data-yui15-dismiss], [data-yui15-toggle], [data-story-line]';
  function sample() {
    if (document.querySelector(old)) trace.oldChrome++;
    const slots = [...document.querySelectorAll('[data-yui15-after]')];
    for (const slot of slots) {
      const extra = slot.cloneNode(true);
      for (const row of extra.querySelectorAll('button.composer-choice-option[data-yui15-reply]')) row.remove();
      if (!slot.matches(panel) || extra.textContent.trim() || extra.querySelector('button,[role="button"],h1,h2,h3,h4,[role="heading"]')) trace.badSlot++;
    }
    const items = document.querySelectorAll('#react-chat-window-root .message-list article[data-message-role="assistant"] .message-bubble');
    const copies = [...items].filter(el => clean(el.textContent).includes(lines[0][1])).length;
    trace.peakOpeningCount = Math.max(copies, trace.peakOpeningCount);
    const shown = new Set();
    for (const el of items) {
      if (!visible(el)) continue;
      const rect = el.getBoundingClientRect();
      const clip = el.closest('.message-list').getBoundingClientRect();
      if (!rect.width || !rect.height || rect.top < Math.max(0,clip.top)-2 || rect.bottom > Math.min(innerHeight,clip.bottom)+2 ||
          rect.left < Math.max(0,clip.left)-2 || rect.right > Math.min(innerWidth,clip.right)+2) continue;
      const text = clean(el.textContent);
      for (const [node, line] of lines) if (line && text.includes(line)) shown.add(node);
      if (mark && text.includes(mark)) {
        if (document.querySelector('.composer-choice-option, [data-yui15-reply]')) trace.terminalOptions++;
        else trace.replyFrames++;
      }
    }
    for (const id of shown) trace.frames[id] = (trace.frames[id] || 0) + 1;
    requestAnimationFrame(sample);
  }
  window.addEventListener('neko:tutorial-completed', () => requestAnimationFrame(sample), { once: true });
}

async function exercise(page, origin, report, screenshot) {
  const { day, locale, draft, typed, dismiss, route, choice } = report;
  const branch = day === 13 ? (choice === 'count' ? 'one' : 'both') : 'default';
  const file = String(day).padStart(2, '0') + '.json';
  const first = require(path.join(root, 'static/tutorial/yui15/after', file))[locale];
  const episode = require(path.join(root, 'static/tutorial/icebreaker/episodes', file))[locale][branch];
  const nodes = { root: day === 13 ? first[branch] : first, ...episode };
  const steps = [route[0], route.slice(0, 2), route];
  const ideas = page.locator(panel);
  const field = page.locator(editor);
  const read = async endpoint => {
    const response = await page.request.get(origin + '/qa/' + endpoint);
    assert.ok(response.ok(), endpoint);
    return response.json();
  };
  // Inspect the actual JSON result on the test side. An unresolved fetch
  // promise is not itself evidence that the fixture received the action.
  async function waitForPeer(label, check, timeout = 12000) {
    const deadline = Date.now() + timeout;
    do {
      if (check(await read('after'))) return;
      await page.waitForTimeout(120);
    } while (Date.now() < deadline);
    assert.fail('Missing story receipt: ' + label);
  }
  const [written, reply] = await read('written');
  const expectedLine = draft || dismiss ? null : typed ? reply : nodes[route].line;
  const existing = written + '…';
  const byNode = Object.fromEntries(['root', ...steps.slice(0,2)].map(k => [k,nodes[k].line]));
  report.slots = [];
  await page.evaluate(observeStory, { expectedLine, written, byNode, panel });

  async function quiet(phase) {
    const peer = await read('after');
    report.checks.push({ phase, peer });
    assert.equal(peer.controllers, 1);
    assert.equal(peer.stream_data, 0);
    assert.equal(peer.start_session, 0);
    assert.equal(peer.status, draft ? 'cancelled' : 'pending');
    assert.deepEqual(peer.calls, [
      { action: 'begin', ok: true, day, branch },
      { action: 'finish', ok: true, day, branch, completed: !draft },
    ]);
    return peer.story;
  }

  async function activateEditor() {
    if (!await field.isVisible()) await page.locator('[data-compact-hit-region-id="capsule:text"]').click();
    await field.click({ timeout: 2500 });
  }
  async function checkDraft(value, inStory = false) {
    await page.waitForFunction(({ value, inStory }) => {
      const el = document.activeElement;
      return el?.matches('#react-chat-window-root textarea.composer-input:enabled') && !el.readOnly &&
        el.value === value && !!el.getClientRects().length && !!document.querySelector('[data-yui15-after]') === inStory;
    }, { value, inStory });
  }
  async function inspect(node, index) {
    const card = ideas.and(page.locator('[data-story-node="' + node + '"]'));
    await card.waitFor({ state: 'visible', timeout: 22000 });
    await page.waitForFunction(id => window.__storyTrace.mounted.some(([node, ok]) => node === id && ok), node);
    assert.equal(await ideas.count(), 1);
    assert.equal(await page.locator('[data-yui15-after]').count(), 1);
    assert.equal(await card.getAttribute('data-choice-source'), 'new_user_icebreaker');
    assert.equal(await page.locator('[data-yui15-practice]').count(), 0);
    assert.equal(await field.inputValue(), '');
    if (node === 'root') assert.equal(await card.evaluate(el => el.contains(document.activeElement)), false);
    const options = card.locator('button.composer-choice-option[data-yui15-reply]');
    assert.equal(await options.count(), 2);
    assert.equal(await card.locator('button').count(), 2);
    assert.deepEqual(await options.locator('.composer-choice-option-text').allTextContents(), nodes[node].replies);
    const chrome = await card.evaluate(el => {
      const rows = [...el.querySelectorAll('button.composer-choice-option[data-yui15-reply]')];
      const clone = el.cloneNode(true);
      for (const btn of clone.querySelectorAll('button.composer-choice-option[data-yui15-reply]')) btn.remove();
      return {
        node: el.dataset.storyNode, turn: el.dataset.storyTurn, surface: window.reactChatWindowHost?.getChatSurfaceMode?.(),
        indices: rows.map(row => row.dataset.yui15Reply), controls: rows.length,
        buttonOnly: !clone.textContent.trim() && !clone.querySelector('button,[role="button"],[role="heading"],.icebreaker-reply-hint'),
        box: rows.map(row => {
          const r = row.getBoundingClientRect();
          return [r.x, r.y, r.width, r.height].map(Math.round);
        }),
      };
    });
    report.slots.push(chrome);
    assert.equal(chrome.surface, 'full');
    if (chrome.turn !== undefined) assert.equal(chrome.turn, String(index+1));
    assert.deepEqual(chrome.indices, ['0','1']);
    assert.ok(chrome.buttonOnly, 'Unexpected extra content in the native choice slot');
    await page.waitForFunction(id => window.__storyTrace.frames[id] >= 2, node, { timeout: 8000 });
    if (day === 13 && index === 0) {
      const room = page.locator('#react-chat-window-root .message-list article[data-message-role="assistant"] .message-bubble-assistant');
      const opening = room.filter({hasText: nodes.root.line});
      report.opening = {bubbles: await room.count(), matched: await opening.count(),
        visible: await opening.first().isVisible(), requests: report.speakRequests};
      assert.deepEqual(report.opening, {bubbles:1, matched:1, visible:true, requests:0});
    }
    for (const option of await options.all()) {
      assert.ok(await option.isEnabled());
      await option.hover({ timeout: 3500 });
    }
    await page.waitForTimeout(250);
    await screenshot(node + '-native');
    return card;
  }

  await page.locator('#yui15-guide[data-day="' + day + '"] [data-yui15-action="start"]').waitFor({ timeout: 30000 });
  assert.deepEqual(await page.evaluate(() => window.__yui15BrowserEvents), [
    { event: 'tutorial-started', day, replay: false, source: 'auto' },
  ]);
  assert.equal((await progress(page)).state.lastAutoShownRound, day);
  if (draft) {
    // Delay only the fixture request. Use the same, editable React textarea
    // that a player can type into while the reservation is in flight.
    await page.route(origin + '/api/icebreaker/tutorial-chat/begin', async route => {
      try {
        await activateEditor();
        await page.keyboard.insertText(existing);
        report.typedBeforeOffer = await field.inputValue() === existing;
      } finally {
        await route.continue();
      }
    });
  }
  if (day === 13) await dayThirteen(page, screenshot, choice);
  else await play({ page, report, screenshot, origin }, day, 0);
  await page.waitForFunction(() => !window.isInTutorial && !window.NekoYui15Schedule.active &&
    !document.querySelector('#yui15-guide, [data-yui15-practice]'));
  await page.evaluate(() => window.NekoSevenDayTutorialState.flush());
  assert.deepEqual((await progress(page)).state.completedRounds, Array.from({ length: day }, (_, i) => i + 1));
  await waitForPeer('initial ticket', peer => peer.status === (draft ? 'cancelled' : 'pending'));

  const clicks = [];
  let final;
  if (draft) {
    assert.ok(report.typedBeforeOffer);
    await checkDraft(existing);
    assert.equal(await page.evaluate(() => window.Yui15AfterChat.presented), false);
    await screenshot('preserved');
    final = await quiet('preserved');
    assert.equal(final.opened, 0);
    assert.equal(final.written, false);
    assert.deepEqual(final.steps, []);
    assert.deepEqual(final.speeches, []);
  } else {
    let node = 'root';
    for (let index = 0; index < 3; index++) {
      const card = await inspect(node, index);
      // The fixture accepts only the actual localized line and never
      // synthesizes audio. Day 13 has already delivered the opener.
      if (day !== 13 || index !== 0) {
        await waitForPeer('spoken ' + node, peer => peer.story.speeches.includes(node));
      }
      const received = await quiet('ready ' + node);
      assert.equal(received.opened, 1);
      assert.equal(received.active, true);
      assert.deepEqual(received.steps, steps.slice(0, index));
      if (index === 1 && typed) {
        await activateEditor();
        await page.keyboard.insertText(written);
        await checkDraft(written, true);
        assert.equal((await quiet('typed, not submitted')).written, false);
        await screenshot('written');
        await page.keyboard.press('Enter');
        break;
      }
      if (index === 1 && dismiss) {
        await activateEditor();
        await checkDraft('', true);
        await page.keyboard.press('Escape');
        break;
      }
      await card.locator('[data-yui15-reply="' + Number(route[index] === 'B') + '"]').click();
      clicks.push([node, route[index]]);
      node = steps[index];
    }
    if (expectedLine) {
      await page.waitForFunction(() => window.__storyTrace.replyFrames >= 2, null, { timeout: 12000 });
      await screenshot('terminal-no-options');
    }
    await waitForPeer('end', peer => peer.story.ended === 1, 22000);
    await page.waitForFunction(() => !document.querySelector(
      '[data-yui15-after], [data-yui15-practice], [data-choice-source="new_user_icebreaker"]'));
    final = await quiet('released');
    assert.equal(final.reason, typed ? 'icebreaker_free_text_release' : dismiss ? 'icebreaker_story_dismissed' : 'icebreaker_handoff');
    assert.equal(final.written, typed);
    assert.equal(final.active, false);
    assert.equal(final.path, node);
    assert.deepEqual(final.steps, steps.slice(0, node.length));
    const spoken = day === 13 ? [...final.steps] : ['root', ...final.steps];
    if (typed) spoken.push(node); // A fresh answer to the same open question.
    assert.deepEqual(final.speeches, spoken);
    await screenshot('released');
    await activateEditor();
    await checkDraft('');
    await page.keyboard.insertText('…');
    await checkDraft('…');
    await screenshot('edited');
  }
  await page.keyboard.press('Control+a');
  await page.keyboard.press('Backspace');
  await page.waitForTimeout(900);
  await checkDraft('');
  assert.deepEqual(await quiet('empty'), final);
  const trace = report.story = await page.evaluate(() => window.__storyTrace);
  assert.equal(trace.wrongSession, false);
  assert.equal(trace.afterAudio, 0, 'Unexpected prerecorded follow-up');
  assert.deepEqual(trace.clicks, clicks);
  assert.deepEqual(trace.choices, dismiss ? [...clicks, [route[0], 'dismiss']] : clicks);
  assert.deepEqual(trace.keys, dismiss ? [[route[0], 'Escape']] : typed ? [[route[0], 'Enter']] : []);
  if (day === 13 && !draft) {
    assert.equal(trace.peakOpeningCount, 1, 'Exactly one native root bubble at a time');
    assert.equal(report.speakRequests, final.speeches.length, 'Unexpected extra speech request');
    assert.ok(!final.speeches.includes('root'));
  }
  assert.equal(trace.oldChrome, 0, 'Obsolete heading, toggle or close button survived');
  assert.equal(trace.badSlot, 0, 'Extra text or controls in the choice slot');
  assert.equal(trace.terminalOptions, 0, 'A choice survived into the terminal answer');
  assert.equal(await page.evaluate(() => window.reactChatWindowHost?.getChatSurfaceMode?.()), 'full');
  assert.equal(await page.locator('.composer-choice-option, [data-yui15-after]').count(), 0);
  assert.deepEqual(trace.typed, typed ? [[route[0], true]] : []);
  assert.deepEqual(trace.mounted.filter(([, ok]) => ok).map(([node]) => node),
    draft ? [] : ['root', ...steps.slice(0, typed || dismiss ? 1 : 2)]);
  assert.equal(report.streams, 0);
  assert.deepEqual(report.external, []);
  assert.deepEqual(report.errors, []);
  assert.deepEqual(report.failures, []);
}

async function main() {
  const { values } = parseArgs({ options: {
    day: { type: 'string' }, out: { type: 'string' }, python: { type: 'string' },
    locale: { type: 'string', default: 'zh-CN' },
    draft: { type: 'boolean', default: false }, typed: { type: 'boolean', default: false },
    dismiss: { type: 'boolean', default: false }, route: { type: 'string' }, choice: { type: 'string' },
  } });
  const { locale, draft, typed, dismiss, out } = values;
  const day = Number(values.day);
  assert([2, 13].includes(day) && out, 'Use --day 2 or --day 13 and --out DIR');
  const route = values.route || (day === 2 ? 'BAB' : 'ABA');
  const choice = values.choice || 'both';
  assert([draft, typed, dismiss].filter(Boolean).length <= 1, 'Choose just one interruption');
  assert.match(route, /^[AB]{3}$/, 'Use --route AAA to BBB');
  assert(!values.choice || day === 13 && ['both','count'].includes(choice), 'Only day 13 accepts --choice both|count');
  fs.mkdirSync(out, { recursive: true });
  const python = values.python || process.env.QA_PYTHON;
  const host = path.join(__dirname, 'story_peer.py');
  const proc = spawn('uv', ['run', '--offline', ...(python ? ['--no-project', '--python', python] : ['--no-sync']),
    'python', '-I', '-B', host, '--locale', locale], {
    cwd: root, env: { ...process.env, YUI15_NATURAL_DAY: String(day) },
    windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
  });
  const closed = once(proc, 'close');
  const lines = createInterface({ input: proc.stdout });
  const report = { day, locale, draft, typed, dismiss, route, choice, streams: 0, checks: [], errors: [], failures: [], external: [] };
  let browser, page, timer, origin;
  const screenshot = name => page.screenshot({ path: path.join(out, name + '.png'), timeout: 5000 });
  try {
    const line = await Promise.race([once(lines, 'line').then(([text]) => text),
      closed.then(() => { throw Error('Local fixture stopped'); }),
      new Promise((_, reject) => { timer = setTimeout(() => reject(Error('Fixture timeout')), 30000); })]);
    clearTimeout(timer);
    assert.match(line, /^READY http:\/\/127\.0\.0\.1:\d+$/);
    origin = line.slice(6);
    browser = await chromium.launch({ channel: 'chromium', headless: true, chromiumSandbox: true, args: [
      '--enable-gpu', '--ignore-gpu-blocklist', '--enable-unsafe-swiftshader', '--mute-audio',
      ...(process.platform === 'win32' ? ['--use-angle=d3d11'] : []),
      '--disable-background-networking', '--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=127.0.0.1',
    ] });
    const context = await browser.newContext({ locale, viewport: { width: 1600, height: 900 },
      serviceWorkers: 'block', permissions: [], acceptDownloads: false });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin === origin || ['data:', 'blob:'].includes(url.protocol)) return route.continue();
      report.external.push(url.protocol);
      return route.abort();
    });
    await context.routeWebSocket(url => url.origin !== origin.replace('http:', 'ws:'), ws => {
      report.external.push('ws:');
      return ws.close();
    });
    page = await context.newPage();
    report.speakRequests = 0;
    page.on('request', req => {
      if (req.method() === 'POST' && new URL(req.url()).pathname === '/api/icebreaker/speak') report.speakRequests++;
    });
    page.setDefaultTimeout(12000);
    page.on('pageerror', e => report.errors.push(e.name));
    page.on('response', res => {
      const pathname = new URL(res.url()).pathname;
      if (res.status() >= 400) report.failures.push([res.status(), pathname]);
    });
    page.on('websocket', ws => ws.on('framesent', ({ payload }) => {
      if (typeof payload !== 'string') return;
      try { if (JSON.parse(payload)?.action === 'stream_data') report.streams++; } catch {}
    }));
    await page.addInitScript(() => {
      window.__yui15BrowserEvents = [];
      for (const event of ['tutorial-started', 'tutorial-completed', 'tutorial-skipped']) {
        addEventListener('neko:' + event, ({ detail }) => {
          if (!detail?.yui15) return;
          const { day, replay, source } = detail;
          window.__yui15BrowserEvents.push({ event, day, replay, source });
        });
      }
    });
    await page.goto(origin + '/', { waitUntil: 'domcontentloaded', timeout: 45000 });
    await page.waitForFunction(() => !!window.live2dManager?.currentModel?.internalModel?.coreModel &&
      window.appState?.socket?.readyState === 1 && !!window.reactChatWindowHost?.openWindow,
    null, { timeout: 35000 });
    await exercise(page, origin, report, screenshot);
    report.ok = true;
    console.log(JSON.stringify({ day, draft, typed, dismiss, path: report.checks.at(-1)?.peer.story.path, checks: report.checks.length, streams: report.streams, ok: true }));
  } catch (error) {
    if (page && !page.isClosed()) await screenshot('failure').catch(() => {});
    throw error;
  } finally {
    clearTimeout(timer);
    if (page && !page.isClosed()) {
      report.events = await page.evaluate(() => window.__yui15BrowserEvents).catch(() => []);
      report.story = await page.evaluate(() => window.__storyTrace).catch(() => null);
      report.final = await page.evaluate(() => ({
        surface: window.reactChatWindowHost?.getChatSurfaceMode?.(), panel: !!document.querySelector('[data-yui15-after]'),
        editor: !!document.querySelector('textarea.composer-input'), presented: window.Yui15AfterChat?.presented,
      })).catch(() => null);
      report.peer = await page.request.get(origin + '/qa/after').then(r => r.json()).catch(() => null);
    }
    try { await browser?.close(); } finally {
      proc.stdin.end();
      await Promise.race([closed, new Promise(resolve => { timer = setTimeout(resolve, 7000); })]);
      clearTimeout(timer);
      if (proc.exitCode === null) proc.kill();
    }
    fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify(report, null, 2) + '\n');
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
