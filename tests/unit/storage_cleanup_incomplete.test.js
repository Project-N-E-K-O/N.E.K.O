// Retained-root cleanup can now delete part of the old directory and answer
// 409 retained_source_cleanup_incomplete. The completion card must say what
// was kept instead of the generic "failed, try again" text.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const script = fs.readFileSync(path.join(root, 'static/app/app-storage-location.js'), 'utf8');
const messages = JSON.parse(fs.readFileSync(path.join(root, 'static/locales/en.json'), 'utf8'));

class FakeElement {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.listeners = {};
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.hidden = false;
    this.disabled = false;
    this.textContent = '';
    this.className = '';
    const classes = new Set();
    this.classList = {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      toggle: (name, force) => (force === undefined ? !classes.delete(name) && classes.add(name) : force ? classes.add(name) : classes.delete(name)),
      contains: (name) => classes.has(name),
    };
  }
  get firstChild() { return this.children[0] || null; }
  appendChild(child) { this.children.push(child); return child; }
  removeChild(child) { this.children = this.children.filter((item) => item !== child); return child; }
  insertBefore(child) { this.children.unshift(child); return child; }
  addEventListener(type, handler) { (this.listeners[type] = this.listeners[type] || []).push(handler); }
  removeEventListener() {}
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] || null; }
  removeAttribute(name) { delete this.attributes[name]; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 0, height: 0 }; }
}

function loadStorageLocation(cleanupResponse, startupResponses = {}) {
  const created = [];
  const toasts = [];
  const requests = [];
  const windowListeners = {};
  const notice = {
    completed: true,
    retained_root_exists: true,
    cleanup_available: true,
    retained_root: 'D:/old/N.E.K.O',
    target_root: 'E:/new/N.E.K.O',
  };
  const document = {
    currentScript: { getAttribute() { return 'false'; } },
    body: new FakeElement('body'),
    documentElement: new FakeElement('html'),
    createElement(tag) { const element = new FakeElement(tag); created.push(element); return element; },
    addEventListener() {},
    removeEventListener() {},
    getElementById() { return null; },
    querySelector() { return null; },
  };
  const window = {
    location: { origin: 'http://localhost' },
    localStorage: { getItem() { return ''; }, setItem() {}, removeItem() {} },
    sessionStorage: { getItem() { return ''; }, setItem() {}, removeItem() {} },
    addEventListener(type, handler) { (windowListeners[type] = windowListeners[type] || []).push(handler); },
    removeEventListener() {},
    confirm() { return true; },
    setTimeout() { return 0; },
    clearTimeout() {},
    showStatusToast(message) { toasts.push(String(message)); },
    safeT(key, fallback) {
      return key.split('.').reduce((value, part) => value && value[part], messages) || fallback;
    },
  };
  async function fetch(url, options) {
    requests.push(String(url));
    if (typeof startupResponses[url] === 'function') return startupResponses[url](options);
    if (startupResponses[url]) return { ok: true, status: 200, json: async () => startupResponses[url] };
    if (String(url).endsWith('/retained-source/cleanup')) {
      return { ok: cleanupResponse.status === 200, status: cleanupResponse.status, json: async () => cleanupResponse.body };
    }
    if (String(url).endsWith('/api/storage/location/status')) {
      return { ok: true, status: 200, json: async () => ({ ok: true, ready: true, completion_notice: notice }) };
    }
    throw new Error(`unexpected request ${url} ${options && options.method}`);
  }
  const context = vm.createContext({ window, document, console, fetch, AbortController, setTimeout: () => 0, clearTimeout() {} });
  vm.runInContext(script, context);
  return { window, windowListeners, created, toasts, requests };
}

async function openCardAndClickCleanup(env) {
  for (const handler of env.windowListeners['neko:startup-greeting-release'] || []) {
    handler({ detail: { released: true } });
  }
  await env.window.appStorageLocation.refreshCompletionNotice();
  const cleanupButton = env.created.find(
    (element) => element.tagName === 'BUTTON' && element.textContent === messages.storage.cleanupRetainedRoot
  );
  assert.ok(cleanupButton, 'completion card shows the cleanup button');
  for (const handler of cleanupButton.listeners.click || []) {
    await handler();
  }
  return cleanupButton;
}

test('partial cleanup names the kept entries and keeps the card usable', async () => {
  const env = loadStorageLocation({
    status: 409,
    body: {
      ok: false,
      error_code: 'retained_source_cleanup_incomplete',
      error: 'raw backend detail',
      remaining_entries: ['config', 'memory'],
    },
  });
  const cleanupButton = await openCardAndClickCleanup(env);

  assert.strictEqual(env.toasts.length, 1);
  assert.ok(env.toasts[0].startsWith(messages.storage.retainedSourceCleanupIncomplete), env.toasts[0]);
  assert.ok(env.toasts[0].endsWith('config, memory'), env.toasts[0]);
  assert.ok(!env.toasts[0].includes(messages.storage.cleanupRetainedRootFailed));
  assert.strictEqual(cleanupButton.disabled, false);
  // The notice is fetched again after the partial cleanup.
  const statusRequests = env.requests.filter((url) => url.endsWith('/api/storage/location/status'));
  assert.strictEqual(statusRequests.length, 2);
});

test('cleanup that leaves other user files says the directory was kept', async () => {
  const env = loadStorageLocation({
    status: 200,
    body: { ok: true, cleaned_root: 'D:/old/N.E.K.O', retained_root_kept: true },
  });
  await openCardAndClickCleanup(env);

  assert.deepStrictEqual(env.toasts, [messages.storage.cleanupRetainedRootDoneKept]);
});

test('cleanup that removes the whole directory keeps the original message', async () => {
  const env = loadStorageLocation({
    status: 200,
    body: { ok: true, cleaned_root: 'D:/old/N.E.K.O', retained_root_kept: false },
  });
  await openCardAndClickCleanup(env);

  assert.deepStrictEqual(env.toasts, [messages.storage.cleanupRetainedRootDone]);
});

for (const failure of ['request', 'probe']) {
  test(`repeated status ${failure} failures show a localized error and allow retry`, async () => {
    const endpoint = '/api/system/status';
    const responses = failure === 'probe'
      ? { [endpoint]: { ok: true, ready: false, status: 'starting', probe_failed: true } }
      : {};
    const env = loadStorageLocation(null, responses);
    let waits = 0;
    env.window.setTimeout = (fn, delay) => {
      if (delay === 250 && ++waits <= 20) queueMicrotask(fn);
      return 1;
    };
    const initialized = env.window.appStorageLocation.init();
    await new Promise(setImmediate);
    assert.strictEqual(env.requests.filter(url => url === endpoint).length, 20);
    assert.ok(env.created.some(element => element.textContent === messages.storage.systemStatusUnavailable));
    responses[endpoint] = { ok: true, ready: true, status: 'ready' };
    const retry = env.created.find(element => element.tagName === 'BUTTON' && element.textContent === messages.common.retry);
    retry.listeners.click[0]();
    assert.strictEqual((await initialized).canContinue, true);
  });
}

for (const stalled of [false, true]) {
  test(`startup deadline covers ${stalled ? 'a stalled request' : 'starting responses'} and resets on retry`, async () => {
    const endpoint = '/api/system/status';
    const responses = {
      [endpoint]: stalled
        ? ({ signal }) => new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason)))
        : { ok: true, ready: false, status: 'starting' },
    };
    const env = loadStorageLocation(null, responses);
    const timers = new Map();
    env.window.setTimeout = (fn, delay) => { timers.set(delay, fn); return delay; };
    env.window.clearTimeout = id => timers.delete(id);
    const initialized = env.window.appStorageLocation.init();
    await new Promise(setImmediate);
    timers.get(180000)();
    if (!stalled) timers.get(250)();
    await new Promise(setImmediate);
    assert.ok(!timers.has(180000));
    assert.ok(env.created.some(element => element.textContent === messages.storage.systemStatusUnavailable));
    assert.strictEqual(env.requests.filter(url => url === endpoint).length, 1);
    responses[endpoint] = { ok: true, ready: true, status: 'ready' };
    const retry = env.created.find(element => element.tagName === 'BUTTON' && element.textContent === messages.common.retry);
    retry.listeners.click[0]();
    assert.strictEqual((await initialized).canContinue, true);
    assert.ok(!timers.has(180000));
  });
}

test('healthy initialization can outlast the transport retry budget', async () => {
  let attempts = 0;
  const responses = { '/api/system/status': { ok: true, ready: false, status: 'starting' } };
  const env = loadStorageLocation(null, responses);
  env.window.setTimeout = (fn, delay) => {
    if (delay === 250) {
      if (++attempts === 24) responses['/api/system/status'] = { ok: true, ready: true, status: 'ready' };
      queueMicrotask(fn);
    }
    return 1;
  };
  const result = await env.window.appStorageLocation.init();
  assert.strictEqual(result.canContinue, true);
  assert.strictEqual(attempts, 24);
});

for (const fromStatus of [false, true]) {
  test(`unreadable root during ${fromStatus ? 'maintenance' : 'bootstrap'} offers retry instead of root selection`, async () => {
    const blocked = { ok: true, ready: false, recovery_required: true, blocking_reason: 'recovery_required',
      error_code: fromStatus ? 'storage_state_invalid' : 'storage_state_unreadable' };
    const responses = {
      '/api/system/status': { ok: true, ready: false, status: 'migration_required' },
      '/api/storage/location/bootstrap': fromStatus ? { migration_pending: true } : blocked,
      '/api/storage/location/status': blocked,
    };
    const env = loadStorageLocation(null, responses);
    const startup = env.window.appStorageLocation.init();
    await new Promise(setImmediate);
    const retry = env.created.find((element) => element.textContent === messages.common.retry);
    const retryView = env.created.find((element) => element.className === 'storage-location-view'
      && element.children.some((shell) => shell.children.some((row) => row.children.includes(retry))));
    assert.strictEqual(retryView.hidden, false);
    assert.ok(env.created.some((element) => element.textContent ===
      (fromStatus ? messages.storage.storageStateInvalid : messages.storage.bootstrapError)));
    responses['/api/system/status'] = { ok: true, ready: true, status: 'ready' };
    retry.listeners.click[0]();
    assert.strictEqual((await startup).canContinue, true);
  });
}

for (const action of ['timer', 'double click', 'external restart']) {
  test(`a transient root read during maintenance keeps a single blocked poll after ${action}`, async () => {
    const status = '/api/storage/location/status';
    const responses = {
      '/api/system/status': { ok: true, ready: false, status: 'migration_required' },
      '/api/storage/location/bootstrap': { migration_pending: true },
      [status]: { ok: true, ready: false, error_code: 'storage_state_unreadable', poll_interval_ms: 1300 },
    };
    const env = loadStorageLocation(null, responses);
    const timers = new Map();
    env.window.setTimeout = (fn, ms) => { timers.set(fn, ms); return fn; };
    env.window.clearTimeout = (fn) => timers.delete(fn);
    let reloads = 0;
    let started = false;
    env.window.location.reload = () => reloads++;
    env.window.appStorageLocation.init().then(() => { started = true; });
    const tick = () => new Promise(setImmediate);
    await tick();
    const retry = env.created.find((element) => element.textContent === messages.common.retry);
    const click = retry.listeners.click[0];
    const nextPoll = () => {
      const [fn] = timers.keys();
      timers.delete(fn);
      fn();
    };
    assert.strictEqual(started, false);
    assert.deepStrictEqual([...timers.values()], [1300]);
    if (action === 'external restart') {
      env.window.appStorageLocation.enterExternalMaintenanceMode({ target_root: '/new/N.E.K.O' });
    } else if (action === 'double click') {
      click();
      click();
    } else {
      nextPoll();
    }
    await tick();
    assert.strictEqual(env.requests.filter((url) => url === status).length, 2);
    assert.strictEqual(env.requests.filter((url) => url === '/api/system/status').length, 1);
    assert.deepStrictEqual([...timers.values()], [1300]);
    assert.strictEqual(started, false);
    assert.strictEqual(reloads, 0);
    responses[status] = { ok: true, ready: true };
    nextPoll();
    await tick();
    assert.strictEqual(reloads, 1);
    assert.strictEqual(started, false);
    assert.strictEqual(timers.size, 0);
  });
}

for (const reason of ['recovery_required', 'selection_required', 'external restart']) {
  test(`restored storage refreshes the blocked view after ${reason}`, async () => {
    const status = '/api/storage/location/status';
    const bootstrap = '/api/storage/location/bootstrap';
    const blocked = reason === 'external restart' ? 'recovery_required' : reason;
    const responses = {
      '/api/system/status': { ok: true, ready: false, status: 'migration_required' },
      [bootstrap]: { migration_pending: true },
      [status]: { ok: true, ready: false, error_code: 'storage_state_unreadable', blocking_reason: 'recovery_required' },
    };
    const env = loadStorageLocation(null, responses);
    const tick = () => new Promise(setImmediate);
    const timers = new Set();
    env.window.setTimeout = (fn) => { timers.add(fn); return fn; };
    env.window.clearTimeout = (fn) => timers.delete(fn);
    let started = false;
    env.window.appStorageLocation.init().then(() => { started = true; });
    await tick();
    responses[status] = { ok: true, ready: false, status: blocked, blocking_reason: blocked };
    const retry = env.created.find((element) => element.textContent === messages.common.retry);
    // A second read error while getting the paths must not unlock startup.
    responses[bootstrap] = { error_code: 'storage_state_unreadable', blocking_reason: 'recovery_required' };
    retry.listeners.click[0]();
    await tick();
    assert.strictEqual(env.requests.filter((url) => url === bootstrap).length, 2);
    assert.strictEqual(timers.size, 1);
    assert.strictEqual(started, false);
    let release;
    responses[bootstrap] = new Promise((resolve) => { release = resolve; });
    retry.listeners.click[0]();
    await tick();
    assert.strictEqual(env.requests.filter((url) => url === bootstrap).length, 3);
    assert.strictEqual(timers.size, 0);
    if (reason === 'external restart') {
      responses[status] = { ok: true, ready: false, blocking_reason: 'migration_pending' };
      env.window.appStorageLocation.enterExternalMaintenanceMode({ target_root: '/new/N.E.K.O' });
    }
    release({ [blocked]: true, blocking_reason: blocked, current_root: '/restored/N.E.K.O' });
    await tick();
    const visible = env.created.filter((el) => el.className === 'storage-location-view' && !el.hidden);
    assert.strictEqual(visible.length, 1);
    const target = {
      'external restart': 'storage-location-progress',
      selection_required: 'storage-location-intro-card',
      recovery_required: 'storage-location-selection-actions',
    }[reason];
    assert.ok(visible[0].firstChild.children.some((el) => el.className.includes(target)));
    assert.strictEqual(timers.size, reason === 'external restart' ? 1 : 0);
    assert.strictEqual(started, false);
  });
}
