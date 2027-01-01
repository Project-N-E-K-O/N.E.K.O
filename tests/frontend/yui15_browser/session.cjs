'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { once } = require('node:events');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../../..');

async function host({ manual, locale, python }) {
  const interpreter = python ? ['--no-project', '--python', python] : ['--no-sync'];
  const proc = spawn('uv', [
    'run', '--offline', ...interpreter, 'python', '-I', '-B', path.join(__dirname, 'host.py'),
    '--locale', locale, ...(manual ? ['--manual'] : []),
  ], { cwd: root, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'] });
  const closed = once(proc, 'close');
  const lines = createInterface({ input: proc.stdout });
  async function close() {
    proc.stdin.end();
    let timeout;
    try {
      await Promise.race([closed, new Promise(resolve => { timeout = setTimeout(resolve, 7000); })]);
    } finally {
      clearTimeout(timeout);
      if (proc.exitCode === null) proc.kill();
    }
  }

  let timeout;
  try {
    const line = await Promise.race([
      once(lines, 'line').then(([text]) => text),
      closed.then(([code]) => { throw new Error('Fixture exited before startup: ' + code); }),
      new Promise((_, reject) => { timeout = setTimeout(() => reject(new Error('Fixture timeout')), 30000); }),
    ]);
    assert.match(line, /^READY http:\/\/127\.0\.0\.1:[0-9]+$/);
    return { origin: line.slice(6), close };
  } catch (err) {
    await close();
    throw err;
  } finally {
    clearTimeout(timeout);
  }
}

function observeTutorial() {
  const events = [];
  window.__yui15BrowserEvents = events;
  for (const event of ['tutorial-started', 'yui15-finale-started', 'tutorial-completed',
    'tutorial-skipped', 'tutorial-ended-without-completion']) {
    window.addEventListener('neko:' + event, ({ detail }) => {
      if (!detail?.yui15) return;
      const { day, replay, source } = detail;
      events.push({ event, day, replay, source, ms: Math.round(performance.now()) });
    });
  }
}

async function auditContext(context, origin, report) {
  await context.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin === origin || ['data:', 'blob:'].includes(url.protocol)) return route.continue();
    report.blocked.push(url.protocol);
    return route.abort();
  });
  await context.routeWebSocket(url => url.origin !== origin.replace('http:', 'ws:'), ws => {
    report.blocked.push('ws:');
    return ws.close();
  });
  await context.addInitScript(observeTutorial);
  context.on('page', page => {
    page.on('pageerror', error => report.errors.push(error.name + ': ' + error.message.slice(0, 180)));
    page.on('websocket', socket => socket.on('framesent', ({ payload }) => {
      if (typeof payload !== 'string') return;
      let frame;
      try { frame = JSON.parse(payload); } catch { return; }
      if (frame.action === 'stream_data') report.chatSends++;
    }));
  });
  context.on('response', response => {
    const { pathname } = new URL(response.url());
    if (response.status() >= 400) report.failures.push([response.status(), pathname]);
    if (pathname.endsWith('.moc3') && response.ok()) report.model = pathname;
    if (response.ok() && pathname.endsWith('/neko-chat-window.iife.js')) report.reactBundle = true;
    if (response.ok() && pathname.endsWith('/neko-pet-shell.iife.js')) report.appBundle = true;
  });
}

async function progress(page) {
  const response = await page.request.get(new URL('/api/seven-day-tutorial/state', page.url()).href);
  assert(response.ok());
  return response.json();
}

async function withHome(opts, exercise) {
  const { locale = 'zh-CN', manual = true, out, python = process.env.QA_PYTHON } = opts;
  fs.mkdirSync(out, { recursive: true });
  const fixture = await host({ manual, locale, python });
  const report = { locale, manual, errors: [], failures: [], blocked: [], chatSends: 0 };
  let browser, page;
  const screenshot = name => page.screenshot({ path: path.join(out, name + '.png'), timeout: 5000 });
  try {
    browser = await chromium.launch({
      channel: 'chromium', headless: true, chromiumSandbox: true,
      args: [
        '--enable-gpu', '--ignore-gpu-blocklist', '--enable-unsafe-swiftshader',
        ...(process.platform === 'win32' ? ['--use-angle=d3d11'] : []),
        '--disable-background-networking', '--disable-renderer-backgrounding',
        '--disable-background-timer-throttling', '--mute-audio',
        '--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=127.0.0.1',
      ],
    });
    const context = await browser.newContext({
      locale, viewport: { width: 1600, height: 900 }, deviceScaleFactor: 1,
      serviceWorkers: 'block', permissions: [], acceptDownloads: false,
    });
    await auditContext(context, fixture.origin, report);
    if (opts.portrait) {
      // The original desktop layout restore path, scoped to this fixture only.
      const layout = {
        model_path: '/static/yui-lolita/yui-lolita.model3.json',
        position: { x: 1475, y: 1125 }, scale: { x: .21, y: .21 },
      };
      const response = await context.request.post(fixture.origin + '/api/config/preferences', { data: layout });
      assert(response.ok(), 'Unable to initialize the disposable actor layout');
      report.portrait = layout;
    }
    page = await context.newPage();
    page.setDefaultTimeout(12000);
    await page.goto(fixture.origin + '/', { waitUntil: 'domcontentloaded', timeout: 45000 });
    await page.waitForFunction(() =>
      window.live2dManager?.currentModel?.internalModel?.coreModel &&
      window.appState?.socket?.readyState === 1 && window.reactChatWindowHost?.openWindow &&
      document.querySelector('#live2d-btn-settings') && document.querySelector('#react-chat-window-root'),
    null, { timeout: 35000 });
    await page.evaluate(() => document.fonts.ready);
    assert.match(report.model || '', /^\/static\/yui-lolita\/.+\.moc3$/);
    assert(report.reactBundle && report.appBundle, 'Expected both production frontend bundles');
    await exercise({ browser, context, page, report, out, screenshot, origin: fixture.origin });
    assert.equal(report.chatSends, 0, 'Unexpected user message sent to socket');
    assert.deepEqual(report.blocked, [], 'Attempt to contact non-fixture origin');
    assert.deepEqual(report.errors, [], 'Browser page errors');
    report.ok = true;
    return report;
  } catch (error) {
    if (page && !page.isClosed()) await screenshot('failure').catch(() => {});
    report.error = error.message;
    throw error;
  } finally {
    if (page && !page.isClosed()) {
      report.events = await page.evaluate(() => window.__yui15BrowserEvents).catch(() => []);
      report.progress = await progress(page).catch(() => null);
    }
    try { await browser?.close(); } finally { await fixture.close(); }
    fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify(report, null, 2) + '\n');
  }
}

module.exports = { progress, withHome };
