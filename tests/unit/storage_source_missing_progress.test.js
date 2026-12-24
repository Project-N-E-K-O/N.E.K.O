// A migration paused because its source (or an entry in it) is missing keeps
// every copy and waits. The maintenance view must say which directory to
// restore instead of the generic "waiting for recovery" text.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const script = flatDomainScript('static/app/app-storage-location.js');

function loadStorageLocation(locale) {
  const messages = JSON.parse(fs.readFileSync(path.join(root, `static/locales/${locale}.json`), 'utf8'));
  const window = {
    location: { origin: 'http://localhost' },
    addEventListener() {},
    safeT(key, fallback) {
      return key.split('.').reduce((value, part) => value && value[part], messages) || fallback;
    },
  };
  const context = vm.createContext({
    window,
    console,
    document: { currentScript: { getAttribute() { return 'false'; } } },
  });
  vm.runInContext(script, context);
  return {
    model: window.appStorageLocation.buildMaintenanceProgressModel,
    cleanupMessage: window.appStorageLocation.buildCleanupIncompleteMessage,
    describeSkipped: window.appStorageLocation.describeV1CatchUpSkipped,
    dismissKey: window.appStorageLocation.buildCompletionNoticeDismissKey,
    messages,
  };
}

for (const locale of ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW']) {
  test(`${locale}: a mismatched work staging copy identifies the transaction for review`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const migration = {
      status: 'rollback_required',
      error_code: 'migration_hobby_stage_review',
      transaction_root: 'E:/new/N.E.K.O/.smtx/0123456789ab',
    };
    const notice = messages.storage.progressHobbyStageReview;
    assert.ok(notice && notice !== messages.storage.progressFailed);
    const progress = model({ lifecycle_state: 'maintenance', migration });
    assert.strictEqual(progress.hasError, true);
    assert.strictEqual(progress.label, notice + ' ' + migration.transaction_root);
    assert.strictEqual(model({ migration: { ...migration, status: 'failed' } }).label, messages.storage.progressFailed);
    assert.strictEqual(model({ migration: { ...migration, error_code: 'migration_rollback_required' } }).label,
      messages.storage.progressFailed);
  });

  test(`${locale}: retained copies name the server directories and a failed save identifies the transaction`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const migration = { status: 'failed', error_code: 'migration_requires_newer_version' };
    const locations = ['D:/copies/one, two', '/home/test/作品 #2'];
    const kept = { ...migration, retained_hobby_paths: [...locations, null, '', {}, locations[0]] };
    assert.ok(messages.storage.retainedHobbyPaths && messages.storage.progressHobbyKeepFailed);
    assert.strictEqual(model({ migration: kept }).label,
      [messages.storage.migrationRequiresNewerVersion, messages.storage.retainedHobbyPaths, ...locations].join('\n'));
    assert.strictEqual(model({ migration: { ...migration, retained_hobby_paths: 'invalid' } }).label,
      messages.storage.migrationRequiresNewerVersion);
    const failed = { status: 'rollback_required', error_code: 'migration_hobby_keep_failed',
      transaction_root: '/saved/transaction-a', target_root: '/not-this-folder' };
    assert.strictEqual(model({ migration: failed }).label,
      messages.storage.progressHobbyKeepFailed + '\n' + failed.transaction_root);
    assert.strictEqual(model({ migration: { ...failed, transaction_root: '' } }).label,
      messages.storage.progressHobbyKeepFailed);
    assert.strictEqual(model({ migration: { ...failed, status: 'failed' } }).label, messages.storage.progressFailed);
  });

  test(`${locale}: the upgrade notice applies only after the migration has stopped safely`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const migration = { status: 'failed', error_code: 'migration_requires_newer_version' };
    const notice = messages.storage.migrationRequiresNewerVersion;
    assert.ok(notice.includes(messages.storage.useCurrent));
    assert.strictEqual(model({ migration }).label, notice);
    assert.strictEqual(model({ migration: { ...migration, source_root: '/old' }, effective_root: '/new' }).label,
      messages.storage.progressFailed);
    assert.strictEqual(model({ migration: { ...migration, status: 'rollback_required' } }).label,
      messages.storage.progressFailed);
    assert.strictEqual(model({ migration: { status: 'failed', error_code: 'other' } }).label,
      messages.storage.progressFailed);
  });
}

for (const locale of ['en', 'zh-CN']) {
  test(locale + ': the server supplies the transaction path even if the root contains a backslash', () => {
    const { model, messages } = loadStorageLocation(locale);
    const migration = {
      status: 'rollback_required',
      error_code: 'migration_publish_conflict',
      target_root: '/tmp/a\\b/N.E.K.O',
      txid: '0123456789abcdef0123456789abcdef',
      transaction_root: '/tmp/a\\b/N.E.K.O/.smtx/server-directory',
    };
    assert.strictEqual(model({ lifecycle_state: 'maintenance', migration }).label,
      messages.storage.progressPublishConflict + ' ' + migration.transaction_root);
    delete migration.transaction_root;
    assert.strictEqual(model({ lifecycle_state: 'maintenance', migration }).label,
      messages.storage.progressPublishConflict + ' /tmp/a\\b/N.E.K.O/.smtx/0123456789ab');
  });

  test(`${locale}: paused migration names the directory to restore`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const progress = model({
      lifecycle_state: 'maintenance',
      migration: {
        status: 'rollback_required',
        error_code: 'migration_source_missing',
        source_root: 'D:/Documents/N.E.K.O',
      },
    });

    assert.strictEqual(progress.hasError, true);
    assert.strictEqual(progress.label, `${messages.storage.progressSourceMissing} D:/Documents/N.E.K.O`);
  });

  test(`${locale}: publish conflict points at the transaction directory`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const progress = model({
      lifecycle_state: 'maintenance',
      migration: {
        status: 'rollback_required',
        error_code: 'migration_publish_conflict',
        target_root: 'E:/new/N.E.K.O',
        txid: '0123456789abcdef0123456789abcdef',
      },
    });

    assert.strictEqual(progress.label, `${messages.storage.progressPublishConflict} E:/new/N.E.K.O/.smtx/0123456789ab`);
  });

  test(`${locale}: publish conflict keeps Windows separators consistent`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const backslash = String.fromCharCode(92);
    const windowsRoot = ['E:', 'new', 'N.E.K.O'].join(backslash);
    const progress = model({
      lifecycle_state: 'maintenance',
      migration: {
        status: 'rollback_required',
        error_code: 'migration_publish_conflict',
        target_root: windowsRoot,
        txid: '0123456789abcdef0123456789abcdef',
      },
    });

    assert.strictEqual(progress.label, `${messages.storage.progressPublishConflict} ${windowsRoot}${backslash}.smtx${backslash}0123456789ab`);
  });

  test(`${locale}: an unreadable stage points at the transaction directory`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const progress = model({
      lifecycle_state: 'maintenance',
      migration: {
        status: 'rollback_required',
        error_code: 'migration_stage_unreadable',
        target_root: 'E:/new/N.E.K.O',
        txid: '0123456789abcdef0123456789abcdef',
      },
    });

    assert.strictEqual(progress.hasError, true);
    assert.strictEqual(progress.label, `${messages.storage.progressStageUnreadable} E:/new/N.E.K.O/.smtx/0123456789ab`);
  });

  test(`${locale}: an unlistable old directory is worded, not shown as a pattern`, () => {
    const { cleanupMessage, messages } = loadStorageLocation(locale);
    const message = cleanupMessage({
      error_code: 'retained_source_cleanup_incomplete',
      remaining_entries: [],
      retained_root_unlistable: true,
    });

    assert.strictEqual(message, messages.storage.retainedRootUnlistable);
  });

  test(`${locale}: kept entries and an unlistable old directory are both reported`, () => {
    const { cleanupMessage, messages } = loadStorageLocation(locale);
    const message = cleanupMessage({
      error_code: 'retained_source_cleanup_incomplete',
      remaining_entries: ['memory', 'config'],
      retained_root_unlistable: true,
    });

    assert.strictEqual(
      message,
      `${messages.storage.retainedSourceCleanupIncomplete} memory, config ${messages.storage.retainedRootUnlistable}`,
    );
  });

  test(`${locale}: data a v1 migration could not bring over is named`, () => {
    const { describeSkipped, messages } = loadStorageLocation(locale);

    assert.strictEqual(
      describeSkipped({ completed: true, v1_catch_up_skipped: ['pngtuber', 'watch_together'] }),
      `${messages.storage.v1CatchUpSkipped} pngtuber, watch_together`,
    );
    assert.strictEqual(describeSkipped({ completed: true, v1_catch_up_skipped: [] }), '');
    assert.strictEqual(describeSkipped({ completed: true }), '');
  });

  test(`${locale}: data left behind later is not hidden by an earlier dismissal`, () => {
    const { dismissKey } = loadStorageLocation(locale);
    const notice = { completed: true, completed_at: 't', target_root: 'E:/new', retained_root: 'D:/old' };

    // Unchanged for a notice without it, so earlier dismissals still hold.
    assert.strictEqual(dismissKey({ ...notice, v1_catch_up_skipped: [] }), dismissKey(notice));
    assert.notStrictEqual(dismissKey({ ...notice, v1_catch_up_skipped: ['pngtuber'] }), dismissKey(notice));
  });

  test(`${locale}: other failed migrations keep the generic text`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const progress = model({
      lifecycle_state: 'maintenance',
      migration: { status: 'rollback_required', error_code: 'migration_rollback_required' },
    });

    assert.strictEqual(progress.label, messages.storage.progressFailed);
  });

  test(`${locale}: an unconfirmed commit shows as paused, not as running`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const progress = model({
      lifecycle_state: 'maintenance',
      migration: { status: 'committing', error_code: 'migration_commit_ambiguous' },
    });

    assert.strictEqual(progress.hasError, true);
    assert.strictEqual(progress.percent, 100);
    assert.strictEqual(progress.label, messages.storage.progressCommitAmbiguous);
  });

  test(`${locale}: a commit in progress still shows as running`, () => {
    const { model, messages } = loadStorageLocation(locale);
    const progress = model({ lifecycle_state: 'maintenance', migration: { status: 'committing' } });

    assert.strictEqual(progress.hasError, false);
    assert.strictEqual(progress.label, messages.storage.progressCommitting);
  });
}
