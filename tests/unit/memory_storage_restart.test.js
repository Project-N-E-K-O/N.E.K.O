'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/memory_browser.js'), 'utf8');
const start = source.indexOf('async function runStorageLocationPreflight(');
const end = source.indexOf('function focusStorageRestartButton(', start);
assert.ok(start >= 0 && end > start);

function memoryPage() {
  const input = { value: 'D:/workspace/N.E.K.O' };
  const posts = [];
  const page = {
    storageLocationSession: {}, storagePreflightState: null, storageRestartInFlight: false,
    window: { showConfirm: async () => true, setTimeout() {}, clearTimeout() {} },
    document: { getElementById: id => id === 'storage-target-root-input' ? input : null,
      body: { classList: { contains: () => true } } },
    console: { warn() {} },
    STORAGE_RESTART_PATIENCE_MS: 1,
    translate: (_key, fallback) => fallback,
    storageErrorMessage: payload => payload.error_code,
    applyStorageTargetRootDisplay: value => value,
    readJsonResponse: async resp => resp.body,
    setStoragePreflightResult() {}, setStoragePreflightBusy() {}, setStorageRestartRequested() {},
    renderStorageRestartButton() {}, focusStorageRestartButton() {}, formatPreflightResult() {},
    notifyStorageRestartInitiated() {}, closeStorageManagerAfterRestartNotice() {},
    preflight: { ok: true, result: 'restart_required', selected_root: input.value,
      selection_source: 'custom', requires_existing_target_confirmation: true, target_work_revision: 'seen' },
    restart: { ok: true, body: { ok: true } },
    fetch: async (url, options) => {
      if (url.endsWith('/preflight')) return { ok: true, body: page.preflight };
      assert.ok(url.endsWith('/restart'));
      posts.push(JSON.parse(options.body));
      return page.restart;
    },
  };
  vm.runInNewContext(source.slice(start, end), page);
  return { page, input, posts, click: page.preflightAndRestartWithStorageLocation };
}

for (const revision of ['seen', '', undefined]) {
  test('memory restart uses the preview revision or omits it for older servers: ' + revision, async () => {
    const { page, click, posts } = memoryPage();
    page.preflight.target_work_revision = revision;
    await click();
    assert.equal(posts[0].confirm_existing_target_content, true);
    assert.equal(posts[0].target_work_revision, revision || undefined);
  });
}

test('work arriving after an empty preview requires another click and fresh confirmation', async () => {
  const { page, click, posts } = memoryPage();
  page.preflight.requires_existing_target_confirmation = false;
  page.restart = { ok: false, status: 409, body: { error_code: 'target_confirmation_required', target_work_revision: 'other' } };
  await click();
  assert.equal(posts.length, 1);
  assert.equal(page.storagePreflightState, null);
  page.preflight = { ...page.preflight, target_work_revision: 'fresh', requires_existing_target_confirmation: true };
  page.window.showConfirm = async () => false;
  await click();
  assert.equal(posts.length, 1);
  page.window.showConfirm = async () => true;
  await click();
  assert.deepEqual(posts.map(p => [p.confirm_existing_target_content, p.target_work_revision]), [[false, 'seen'], [true, 'fresh']]);
});

test('an edit while preflight is in flight never restarts the previous directory', async () => {
  const { input, click, posts } = memoryPage();
  const pending = click();
  input.value = 'E:/elsewhere/N.E.K.O';
  await pending;
  assert.deepEqual(posts, []);
});

for (const changed of ['input', 'preview', 'session']) {
  test('memory confirmation is invalidated when the ' + changed + ' changes', async () => {
    const { page, input, click, posts } = memoryPage();
    page.window.showConfirm = async () => {
      if (changed === 'input') input.value = 'E:/elsewhere/N.E.K.O';
      if (changed === 'preview') page.storagePreflightState = { ...page.preflight, target_work_revision: 'other' };
      if (changed === 'session') page.storageLocationSession = {};
      return true;
    };
    await click();
    assert.deepEqual(posts, []);
  });
}
