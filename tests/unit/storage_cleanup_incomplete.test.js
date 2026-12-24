// Retained-root cleanup can now delete part of the old directory and answer
// 409 retained_source_cleanup_incomplete. The completion card must say what
// was kept instead of the generic "failed, try again" text.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const script = flatDomainScript('static/app/app-storage-location.js');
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

function loadStorageLocation(cleanupResponse, startupResponses = {}, domainScript = script) {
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
    if (typeof startupResponses[url] === 'function') return startupResponses[url](options?.body ? JSON.parse(options.body) : options);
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
  vm.runInContext(domainScript, context);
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

  // The card covers the status toast, so the kept entries are named in the card itself.
  assert.deepStrictEqual(env.toasts, []);
  const note = env.created.find((el) => el.className === 'storage-location-completion-skipped');
  assert.strictEqual(note.hidden, false);
  assert.ok(note.textContent.startsWith(messages.storage.retainedSourceCleanupIncomplete), note.textContent);
  assert.ok(note.textContent.endsWith('config, memory'), note.textContent);
  assert.ok(!note.textContent.includes(messages.storage.cleanupRetainedRootFailed));
  assert.strictEqual(cleanupButton.disabled, false);
  // The notice is fetched again after the partial cleanup.
  const statusRequests = env.requests.filter((url) => url.endsWith('/api/storage/location/status'));
  assert.strictEqual(statusRequests.length, 2);
});

test('partial cleanup is reported without waiting for the status refresh', async () => {
  const statusUrl = '/api/storage/location/status';
  let env = null;
  env = loadStorageLocation({
    status: 409,
    body: { ok: false, error_code: 'retained_source_cleanup_incomplete', remaining_entries: ['config'] },
  }, {
    // The refresh that follows the cleanup never answers.
    get [statusUrl]() {
      if (env.requests.some((url) => url.endsWith('/retained-source/cleanup'))) return new Promise(() => {});
      return {
        ok: true,
        ready: true,
        completion_notice: { completed: true, retained_root_exists: true, cleanup_available: true, retained_root: 'D:/old/N.E.K.O' },
      };
    },
  });
  await Promise.race([openCardAndClickCleanup(env), new Promise((resolve) => setImmediate(resolve))]);

  assert.strictEqual(env.requests.filter((url) => url === statusUrl).length, 2);
  const note = env.created.find((el) => el.className === 'storage-location-completion-skipped');
  assert.strictEqual(note.hidden, false);
  assert.ok(note.textContent.endsWith('config'), note.textContent);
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

for (const afterRestart of [false, true]) {
  test(`a migration needing a newer version offers the original folder on ${afterRestart ? 'restart' : 'startup'}`, async () => {
    const bootstrap = '/api/storage/location/bootstrap';
    const status = '/api/storage/location/status';
    const select = '/api/storage/location/select';
    const migration = { status: 'failed', error_code: 'migration_requires_newer_version', source_root: 'D:/old/N.E.K.O' };
    const recovery = { blocking_reason: 'recovery_required', recovery_required: true, current_root: migration.source_root, migration };
    const responses = {
      '/api/system/status': { ok: true, ready: false, status: 'migration_required' },
      [bootstrap]: afterRestart ? { migration_pending: true } : recovery,
      [select]: { ok: true, result: 'continue_current_session' },
    };
    let release;
    if (afterRestart) responses[status] = new Promise((resolve) => { release = resolve; });
    const env = loadStorageLocation(null, responses);
    const startup = env.window.appStorageLocation.init();
    await new Promise(setImmediate);
    if (afterRestart) {
      responses[bootstrap] = recovery;
      release({ ok: true, ready: false, blocking_reason: 'recovery_required', migration_stage: 'failed', migration });
      await new Promise(setImmediate);
    }
    const banner = env.created.find((el) => el.className === 'storage-location-banner');
    assert.strictEqual(banner.hidden, false);
    assert.strictEqual(banner.textContent, messages.storage.migrationRequiresNewerVersion);
    assert.strictEqual(env.requests.includes(select), false);
    const current = env.created.find((el) => el.tagName === 'BUTTON' && el.textContent === messages.storage.useCurrent);
    current.listeners.click[0]();
    assert.strictEqual((await startup).reason, 'continue_current_session');
    assert.strictEqual(env.requests.filter((url) => url === select).length, 1);
  });
}

test('retained work directories are shown in the recovery banner before choosing the original folder', async () => {
  const copies = ['D:/backups/first', 'E:/保留的作品'];
  const migration = { status: 'failed', error_code: 'migration_requires_newer_version',
    source_root: 'D:/old', retained_hobby_paths: copies };
  const env = loadStorageLocation(null, {
    '/api/system/status': { ok: true, ready: false, status: 'migration_required' },
    '/api/storage/location/bootstrap': { blocking_reason: 'recovery_required', recovery_required: true,
      current_root: migration.source_root, migration },
  });
  env.window.appStorageLocation.init();
  await new Promise(setImmediate);
  const banner = env.created.find((el) => el.className === 'storage-location-banner');
  assert.strictEqual(banner.textContent,
    [messages.storage.migrationRequiresNewerVersion, messages.storage.retainedHobbyPaths, ...copies].join('\n'));
  assert.deepStrictEqual(env.requests, ['/api/system/status', '/api/storage/location/bootstrap']);
});

test('a completed migration shows retained works on the existing card alongside any older skipped entries', async () => {
  const copies = ['/kept/original'];
  const notice = { completed: true, retained_root_exists: true, retained_root: '/old',
    target_root: '/new', v1_catch_up_skipped: ['watch_together'] };
  const env = loadStorageLocation(null, {
    '/api/storage/location/status': { ok: true, ready: true, completion_notice: notice,
      migration: { status: 'completed', retained_hobby_paths: copies } },
  });
  const app = env.window.appStorageLocation;
  env.windowListeners['neko:startup-greeting-release'][0]({ detail: { released: true } });
  await app.refreshCompletionNotice();
  const note = env.created.find((el) => el.className === 'storage-location-completion-skipped');
  assert.strictEqual(note.hidden, false);
  assert.strictEqual(note.textContent,
    [app.describeV1CatchUpSkipped(notice), messages.storage.retainedHobbyPaths, ...copies].join('\n'));
  assert.notStrictEqual(app.buildCompletionNoticeDismissKey(notice),
    app.buildCompletionNoticeDismissKey({ ...notice, retained_hobby_paths: copies }));
  assert.ok(!env.requests.some((url) => url.endsWith('/cleanup')));
});

for (const status of ['', 'failed']) test('recovered copies are shown when ready without claiming success: ' + status, async () => {
  const copy = '/other/companion/hobbies.neko-kept-111111111111';
  const env = loadStorageLocation(null, {
    '/api/storage/location/status': { ok: true, ready: true, effective_root: '/original',
      completion_notice: { completed: false }, migration: { status, retained_hobby_paths: [copy] } },
  });
  env.windowListeners['neko:startup-greeting-release'][0]({ detail: { released: true } });
  await env.window.appStorageLocation.refreshCompletionNotice();
  const note = env.created.find(el => el.className === 'storage-location-completion-skipped');
  assert.strictEqual(note.textContent, [messages.storage.retainedHobbyPaths, copy].join('\n'));
  assert.ok(env.created.some(el => el.textContent === messages.storage.retainedHobbyTitle));
  assert.ok(!env.created.some(el => el.textContent === messages.storage.completionTitle));
  assert.ok(env.created.find(el => el.textContent === messages.storage.cleanupRetainedRoot).hidden);
  assert.deepStrictEqual(env.requests, ['/api/storage/location/status']);
});

test('a remounted volume only shows a location to check, without claiming the original is there', async () => {
  const copy = '/volume/companion/hobbies.neko-kept-111111111111';
  const env = loadStorageLocation(null, {
    '/api/storage/location/status': { ok: true, ready: true,
      migration: { status: '', retained_hobby_paths: [], unverified_hobby_paths: [copy] } },
  });
  env.windowListeners['neko:startup-greeting-release'][0]({ detail: { released: true } });
  const app = env.window.appStorageLocation;
  await app.refreshCompletionNotice();
  const note = env.created.find(el => el.className === 'storage-location-completion-skipped');
  assert.strictEqual(note.textContent, [messages.storage.unverifiedHobbyPaths, copy].join('\n'));
  assert.notStrictEqual(app.buildCompletionNoticeDismissKey({ retained_hobby_paths: [copy] }),
    app.buildCompletionNoticeDismissKey({ unverified_hobby_paths: [copy] }));
  assert.ok(env.created.find(el => el.textContent === messages.storage.cleanupRetainedRoot).hidden);
});

test('continuing at the original root fetches retained work without a reload and waits for the tutorial', async () => {
  const copies = ['/volume/companion/hobbies.neko-kept-111111111111'];
  const env = loadStorageLocation(null, {
    '/api/system/status': { ok: true, ready: false, status: 'migration_required' },
    '/api/storage/location/bootstrap': { current_root: '/original', recovery_required: true,
      blocking_reason: 'recovery_required', migration: { status: 'failed' } },
    '/api/storage/location/select': { ok: true, result: 'continue_current_session' },
    '/api/storage/location/status': { ok: true, ready: true,
      migration: { status: '', retained_hobby_paths: copies } },
  });
  const queued = [];
  env.window.setTimeout = (callback, delay) => { if (delay === 0) queued.push(callback); return 1; };
  env.window.appStorageLocation.init();
  await new Promise(setImmediate);
  const button = env.created.find(el => el.textContent === messages.storage.useCurrent);
  button.listeners.click[0]();
  await new Promise(setImmediate);
  for (const tick of queued) await tick();
  assert.ok(env.requests.includes('/api/storage/location/status'));
  assert.ok(!env.created.some(el => el.textContent === messages.storage.retainedHobbyTitle));
  env.windowListeners['neko:startup-greeting-release'][0]({ detail: { released: true } });
  assert.ok(env.created.some(el => el.textContent === messages.storage.retainedHobbyTitle));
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

async function launchPreview(revision, requiresConfirmation) {
  const target = 'E:/new/N.E.K.O';
  const preview = { ok: true, result: 'restart_required', target_root: target, target_work_revision: revision,
    requires_existing_target_confirmation: requiresConfirmation };
  const posts = [];
  const replies = [];
  const env = loadStorageLocation(null, {
    '/api/system/status': { ok: true, ready: false, status: 'migration_required' },
    '/api/storage/location/bootstrap': {
      blocking_reason: 'recovery_required', recovery_required: true, current_root: 'D:/old/N.E.K.O', recommended_root: target,
    },
    '/api/storage/location/select': preview,
    '/api/storage/location/restart': (body) => {
      posts.push(body);
      return replies.shift() || { ok: true, json: async () => ({ ok: true, result: 'restart_initiated' }) };
    },
    '/api/storage/location/status': new Promise(() => {}),
  });
  const button = label => env.created.find(el => el.tagName === 'BUTTON' && el.textContent === label);
  env.window.appStorageLocation.init();
  await new Promise(setImmediate);
  button(messages.storage.useRecommended).listeners.click[0]();
  await new Promise(setImmediate);
  return {
    window: env.window, posts,
    click: () => button(messages.storage.confirmRestart).listeners.click[0](),
    conflict: (options = {}) => replies.push({ ok: false, status: 409, json: async () => ({
      ...preview, ok: false, error_code: 'target_confirmation_required',
      requires_existing_target_confirmation: true, target_work_revision: 'changed', ...options,
    }) }),
  };
}

for (const existing of [true, false]) {
  test('startup sends the selected work revision, existing=' + existing, async () => {
    const page = await launchPreview('seen', existing);
    await page.click();
    assert.equal(page.posts[0].target_work_revision, 'seen');
    assert.equal(page.posts[0].confirm_existing_target_content, existing);
  });
}

test('an empty legacy preview needs a new confirmation for work that arrived later', async () => {
  const page = await launchPreview(undefined, false);
  page.conflict();
  let asks = 0;
  page.window.confirm = () => { asks++; return true; };
  await page.click();
  assert.equal(asks, 1);
  assert.ok(!('target_work_revision' in page.posts[0]));
  assert.equal(page.posts[1].target_work_revision, 'changed');
  assert.equal(page.posts[1].confirm_existing_target_content, true);
});

test('a blocked refresh cannot lead to a second restart submission', async () => {
  const page = await launchPreview('empty', false);
  page.conflict({ blocking_error_code: 'target_confirmation_required', target_work_revision: '' });
  await page.click();
  assert.equal(page.posts.length, 1);
});

test('a stale confirmation is not reused after a conflict or a newer selection', async () => {
  const page = await launchPreview('old', true);
  page.conflict();
  await page.click();
  assert.equal(page.posts.length, 1);
  page.window.confirm = () => false;
  await page.click();
  assert.equal(page.posts.length, 1);
  page.window.confirm = () => true;
  await page.click();
  assert.deepEqual(page.posts.map(p => p.target_work_revision), ['old', 'changed']);
});

test('a different window taking over during confirmation cancels this restart', async () => {
  const page = await launchPreview('seen', true);
  page.window.confirm = () => {
    page.window.appStorageLocation.enterExternalMaintenanceMode({ selected_root: 'F:/elsewhere' });
    return true;
  };
  await page.click();
  assert.deepEqual(page.posts, []);
});

test('the standalone storage module keeps the pending startup decision on cancellation', async () => {
  // Force the same type erasure as the dependency-free VM on Node 22.13+.
  const strip = require('node:module').stripTypeScriptTypes;
  const missing = path.join(__dirname, 'no-app-shell', 'package.json');
  let erased = false;
  const standalone = flatDomainScript('static/app/app-storage-location.js', strip ? {
    appShellPackageJson: missing,
    reactChatPackageJson: missing,
    nodePath: '',
    stripTypeScriptTypes(source, options) {
      assert.strictEqual(options.mode, 'strip');
      erased = true;
      return strip(source, options);
    },
  } : {});
  if (strip) assert.ok(erased);
  const system = '/api/system/status';
  const bootstrap = '/api/storage/location/bootstrap';
  const select = '/api/storage/location/select';
  const env = loadStorageLocation(null, {
    [system]: { ok: true, ready: false, status: 'migration_required' },
    [bootstrap]: { recovery_required: true, current_root: '/temporary' },
    [select]: { ok: true, result: 'continue_current_session' },
  }, standalone);
  assert.deepStrictEqual(env.requests, []); // The memory browser opts out of auto-start.
  let settled = false;
  const barrier = env.window.appStorageLocation.init().then(result => {
    settled = true;
    return result;
  });
  const waiting = env.window.appStorageLocation.waitUntilMainUiAllowed();
  await new Promise(setImmediate);
  const button = text => env.created.find(el => el.tagName === 'BUTTON' && el.textContent === text);
  const pick = button(messages.storage.pickFolder);
  let cancel;
  // A preload bridge may arrive after the domain was initialized.
  env.window.nekoHost = { pickDirectory: () => new Promise(resolve => { cancel = resolve; }) };
  const pending = pick.listeners.click[0]();
  assert.ok(pick.disabled);
  cancel({ cancelled: true });
  await pending;
  assert.strictEqual(settled, false);
  assert.strictEqual(pick.disabled, false);
  assert.deepStrictEqual(env.requests, [system, bootstrap]);
  button(messages.storage.useCurrent).listeners.click[0]();
  const result = await barrier;
  assert.strictEqual(await waiting, result);
  assert.strictEqual(result.reason, 'continue_current_session');
  assert.deepStrictEqual(env.requests, [system, bootstrap, select]);
});
