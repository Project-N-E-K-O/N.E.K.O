'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const MEMORY_BROWSER_PATH = path.resolve(__dirname, '../../static/js/memory_browser.js');
const EN_LOCALE_PATH = path.resolve(__dirname, '../../static/locales/en.json');

function extractFunction(source, name) {
  const asyncStart = source.indexOf(`async function ${name}(`);
  if (asyncStart !== -1) {
    return extractBraceBlock(source, asyncStart);
  }
  const start = source.indexOf(`function ${name}(`);
  assert.notEqual(start, -1, `Could not find ${name}`);
  return extractBraceBlock(source, start);
}

function extractBraceBlock(source, start) {
  const braceStart = source.indexOf('{', start);
  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let escaped = false;
  for (let i = braceStart; i < source.length; i += 1) {
    const ch = source[i];
    if (escaped) {
      escaped = false;
      continue;
    }
    if (ch === '\\') {
      escaped = true;
      continue;
    }
    if (inSingle) {
      if (ch === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      if (ch === '"') inDouble = false;
      continue;
    }
    if (inTemplate) {
      if (ch === '`') inTemplate = false;
      continue;
    }
    if (ch === "'") { inSingle = true; continue; }
    if (ch === '"') { inDouble = true; continue; }
    if (ch === '`') { inTemplate = true; continue; }
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error('Unclosed function block');
}

function buildSaveHarness(responsePayload) {
  const source = fs.readFileSync(MEMORY_BROWSER_PATH, 'utf8');
  const enLocale = JSON.parse(fs.readFileSync(EN_LOCALE_PATH, 'utf8'));

  const interpolateFn = extractFunction(source, 'interpolateText');
  const translateFn = extractFunction(source, 'translate');
  const saveOnceFn = extractFunction(source, 'saveCurrentMemoryOnce');
  const saveFn = extractFunction(source, 'saveCurrentMemory');
  const bindBackupFn = extractFunction(source, 'bindRecentBackupClear');

  const statuses = [];
  const context = {
    currentMemoryFile: 'recent_demo.json',
    currentMemoryFingerprint: 'fp-1',
    currentMemoryIdentityToken: 'id-1',
    memoryFileRequestId: 1,
    memorySaveRequestId: 0,
    memorySaveInFlight: null,
    memoryEditRevision: 1,
    recentSubmitted: null,
    recentClearSelection: null,
    recentBackupClearSelection: null,
    recentBackupClearIdentityToken: null,
    chatData: [{ role: 'human', text: 'hi' }],
    PARENT_ORIGIN: 'http://127.0.0.1:48911',
    window: {
      t(key, params = {}) {
        const raw = key.split('.').reduce((acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined), enLocale);
        if (typeof raw !== 'string') return key;
        return raw.replace(/\{\{\s*([\w.-]+)\s*\}\}/g, (m, name) => (
          Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : m
        ));
      },
    },
    fetch: async () => ({
      ok: false,
      status: 409,
      json: async () => responsePayload,
    }),
    paintRecentSaving() {},
    syncRecentDirty() {},
    showSaveStatus(msg, ok) {
      statuses.push({ msg, ok });
    },
    Promise,
    JSON,
    String,
    Object,
    Array,
  };

  vm.createContext(context);
  vm.runInContext(`${interpolateFn}\n${translateFn}\n${bindBackupFn}\n${saveOnceFn}\n${saveFn}`, context);
  return { context, statuses, enLocale };
}

test('R1111-P2-31: saveCurrentMemory maps 409 codes via i18n instead of raw Chinese data.error', async () => {
  for (const [code, rawError, localeKey] of [
    ['RECENT_FILE_CONFLICT', '近期记忆已在其他任务中更新，请重新加载并合并后再保存', 'recentFileConflict'],
    ['RECENT_FILE_THEATER_READONLY', '小剧场记忆不能在记忆浏览器中编辑，请重新加载后再保存', 'recentFileTheaterReadonly'],
    ['RECENT_FILE_CLEAR_INVALID', '清空对话时请移除全部对话，保留所有备忘录。', 'recentClearInvalid'],
  ]) {
    const { context, statuses, enLocale } = buildSaveHarness({
      success: false,
      code,
      error: rawError,
    });
    const ok = await context.saveCurrentMemory();
    assert.equal(ok, false);
    assert.equal(statuses.length, 1);
    assert.equal(statuses[0].ok, false);
    assert.ok(
      statuses[0].msg.includes(enLocale.memory[localeKey]),
      `expected localized message for ${code}, got: ${statuses[0].msg}`,
    );
    assert.equal(/[\u4e00-\u9fff]/.test(statuses[0].msg), false, `unexpected Chinese in en status: ${statuses[0].msg}`);
  }
});

test('a failed clear can be retried, but a committed clear only warns about leftover backups', async () => {
  const response = { success: false, error: 'write failed' };
  const { context, statuses, enLocale } = buildSaveHarness(response);
  Object.assign(context, {
    chatData: [],
    recentClearSelection: context.memoryFileRequestId,
    memoryHasUnsavedChanges: false,
    memoryUnsavedSwitchBusy: false,
    recentConversation: () => [],
    renderChatEdit() {},
  });
  assert.equal(await context.saveCurrentMemory(), false);
  assert.equal(context.recentClearSelection, context.memoryFileRequestId);
  Object.assign(response, { success: true, recovery_backup_cleanup_failed: true });
  assert.equal(await context.saveCurrentMemory(), true);
  assert.equal(context.recentClearSelection, null);
  assert.deepEqual(statuses[1], { msg: enLocale.memory.recoveryBackupCleanupFailed, ok: 'error' });
});

function backupClearHarness() {
  const response = { success: true, fingerprint: 'fp-2', identity_token: 'id-2', recovery_backup_cleanup_failed: true };
  const read = { content: JSON.stringify([{ type: 'system', data: { content: 'memo' } }]), fingerprint: 'fp-read', identity_token: 'id-2' };
  const { context, statuses, enLocale } = buildSaveHarness(response);
  const source = fs.readFileSync(MEMORY_BROWSER_PATH, 'utf8');
  const requests = [];
  const label = { dataset: {} };
  const clear = { dataset: {}, querySelector: () => label };
  Object.assign(context, {
    document: {
      getElementById: id => id === 'clear-memory-btn' ? clear : { classList: { contains: () => false } },
      querySelectorAll: () => [],
    },
    recentState: 'ready',
    recentReloading: false,
    recentMemoEdit: null,
    rowTransitions: { isExiting: () => false },
    memoryUnsavedSwitchBusy: false,
    recentClearSelection: context.memoryFileRequestId,
    chatData: [{ role: 'system', text: 'memo' }, { role: 'system', text: 'story', theater: true }],
    commitRecentEdits() {},
    keepRecentPlace: paint => paint(),
    setRecentState: state => { context.recentState = state; },
    renderChatEdit() {},
    dismissSaveStatus() {},
    syncRecentDirty() {
      context.memoryHasUnsavedChanges = context.countRecentChanges() > 0;
      context.syncRecentTools();
    },
    fetch: async (_, options) => {
      if (!options) return { ok: true, json: async () => read };
      requests.push(JSON.parse(options.body));
      return { json: async () => response };
    },
  });
  context.window.showConfirm = async () => true;
  for (const name of ['isRecentMemo', 'recentConversation', 'countChangesSince', 'countRecentChanges',
    'parseRecentFile', 'extractDataContent', 'isTheaterMemoryItem', 'readRecentMemoryTime', 'recentItemMetadata',
    'loadRecentFile', 'reloadRecentFile', 'discardRecentChanges', 'isRecentSaving',
    'noteRecentChange', 'clearRecentLines', 'syncRecentTools', 'clearMemoEdit', 'dropRecentEdits']) {
    vm.runInContext(extractFunction(source, name), context);
  }
  return { context, enLocale, clear, label, requests, response, read, statuses };
}

test('leftover backups need another explicit clear and Save, even with no dialogue left', async () => {
  const { context, clear, label, requests, response, statuses, enLocale } = backupClearHarness();
  assert.equal(await context.saveCurrentMemory(), true);
  assert.equal(context.memoryHasUnsavedChanges, false);
  assert.equal(clear.hidden, false);
  assert.equal(clear.disabled, false);
  assert.equal(label.textContent, enLocale.memory.recentClearBackups);

  // An ordinary memo save must not clean up recovery copies.
  context.chatData[0].text = 'updated memo';
  Object.assign(response, { fingerprint: 'fp-3', recovery_backup_cleanup_failed: false });
  assert.equal(await context.saveCurrentMemory(), true);
  assert.ok(!('clear_dialogue' in requests[1]));
  assert.equal(clear.disabled, false);

  context.clearRecentLines();
  assert.equal(requests.length, 2);
  assert.equal(statuses.at(-1).msg, enLocale.memory.recentClearBackupsHint);
  assert.equal(context.countRecentChanges(), 1);
  assert.equal(clear.disabled, true);
  assert.equal(await context.saveCurrentMemory(), true);
  assert.equal(requests[2].clear_dialogue, true);
  assert.equal(requests[2].fingerprint, 'fp-3');
  assert.equal(requests[2].identity_token, 'id-2');
  assert.deepEqual(requests[2].chat.map(row => row.text), ['updated memo', 'story']);
  assert.equal(context.memoryHasUnsavedChanges, false);
  assert.equal(clear.hidden, true);
});

test('a backup clear cannot follow a new file selection', async () => {
  const { context, clear, requests } = backupClearHarness();
  assert.equal(await context.saveCurrentMemory(), true);
  context.clearRecentLines();
  assert.equal(context.memoryHasUnsavedChanges, true);
  context.memoryFileRequestId++;
  context.dropRecentEdits();
  context.syncRecentDirty();
  assert.equal(clear.hidden, true);
  assert.equal(context.memoryHasUnsavedChanges, false);
  assert.equal(await context.saveCurrentMemory(), true);
  assert.ok(!('clear_dialogue' in requests[1]));
});

for (const action of ['refresh', 'discard']) {
  test(`${action} preserves a same-identity backup warning without granting permission to clear`, async () => {
    const { context, clear, label, enLocale, requests, response, read } = backupClearHarness();
    assert.equal(await context.saveCurrentMemory(), true);
    if (action === 'discard') {
      context.clearRecentLines();
      assert.equal(context.memoryHasUnsavedChanges, true);
      await context.discardRecentChanges();
    } else {
      await context.reloadRecentFile(false);
    }
    assert.equal(context.currentMemoryFingerprint, read.fingerprint);
    assert.equal(context.memoryHasUnsavedChanges, false);
    assert.equal(context.recentClearSelection, null);
    assert.equal(clear.hidden, false);
    assert.equal(clear.disabled, false);
    assert.equal(label.textContent, enLocale.memory.recentClearBackups);
    assert.equal(requests.length, 1);

    context.chatData[0].text = 'updated memo';
    response.recovery_backup_cleanup_failed = false;
    assert.equal(await context.saveCurrentMemory(), true);
    assert.ok(!('clear_dialogue' in requests[1]));
    context.clearRecentLines();
    assert.equal(context.countRecentChanges(), 1);
    assert.equal(await context.saveCurrentMemory(), true);
    assert.equal(requests[2].clear_dialogue, true);
    assert.equal(clear.hidden, true);
  });
}

test('a changed or missing identity retires the backup warning even if the old token returns', async () => {
  for (const token of ['replacement', null, '']) {
    const { context, clear, read } = backupClearHarness();
    assert.equal(await context.saveCurrentMemory(), true);
    read.identity_token = token;
    await context.reloadRecentFile(false);
    assert.equal(clear.hidden, true);
    read.identity_token = 'id-2';
    await context.reloadRecentFile(false);
    assert.equal(clear.hidden, true);
  }
});

test('a memo save cannot transfer the backup warning to a different identity', async () => {
  const { context, clear, requests, response } = backupClearHarness();
  assert.equal(await context.saveCurrentMemory(), true);
  context.chatData[0].text = 'updated memo';
  Object.assign(response, { identity_token: 'id-3', recovery_backup_cleanup_failed: false });
  assert.equal(await context.saveCurrentMemory(), true);
  assert.ok(!('clear_dialogue' in requests[1]));
  assert.equal(clear.hidden, true);
});

test('new dialogue takes precedence over a backup retry and counts only the deleted lines', async () => {
  const { context, label, enLocale, read } = backupClearHarness();
  assert.equal(await context.saveCurrentMemory(), true);
  read.content = JSON.stringify([{ type: 'human', data: { content: 'new line' } }]);
  await context.reloadRecentFile(false);
  assert.equal(label.textContent, enLocale.memory.recentClear);
  context.document.querySelectorAll = () => [{}];
  context.exitChatItems = (_, done) => done();
  context.clearRecentLines();
  assert.equal(context.chatData.length, 0);
  assert.equal(context.countRecentChanges(), 1);
});

test('failed reads retain the warning for a verified retry and stale responses cannot remove it', async () => {
  const { context, clear, read } = backupClearHarness();
  assert.equal(await context.saveCurrentMemory(), true);
  const fetch = context.fetch;
  context.fetch = async () => { throw Error('offline'); };
  await context.reloadRecentFile(false);
  assert.equal(clear.hidden, false);
  context.clearRecentLines();
  await context.discardRecentChanges();
  assert.equal(context.recentState, 'error');
  assert.equal(context.recentClearSelection, null);
  assert.equal(clear.hidden, true);
  let finish;
  context.fetch = () => new Promise(resolve => { finish = resolve; });
  const stale = context.reloadRecentFile(true);
  context.fetch = fetch;
  await context.reloadRecentFile(true);
  finish({ ok: true, json: async () => ({ ...read, identity_token: 'stale' }) });
  await stale;
  assert.equal(context.recentState, 'ready');
  assert.equal(clear.hidden, false);
  assert.equal(clear.disabled, false);
  assert.equal(context.memoryHasUnsavedChanges, false);
});
