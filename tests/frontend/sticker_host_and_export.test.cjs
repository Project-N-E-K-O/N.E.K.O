const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const ROOT = path.join(__dirname, '../..');

function readRepo(relPath) {
  return fs.readFileSync(path.join(ROOT, relPath), 'utf8');
}

function loadChatExport(messages, documentOverrides = {}) {
  const source = flatDomainScript('static/app/app-chat-export.js');
  const host = {
    getState() { return { messages }; },
  };
  const windowObj = {
    location: { origin: 'http://127.0.0.1:48911', href: 'http://127.0.0.1:48911/' },
    reactChatWindowHost: host,
    t(key) {
      if (key === 'chat.exportStickerLabel') return 'Sticker';
      if (key === 'chat.exportImageLabel') return 'Image';
      return key;
    },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
  };
  const documentObj = {
    readyState: 'complete',
    documentElement: { lang: 'en', getAttribute() { return 'light'; } },
    getElementById() { return null; },
    querySelector() { return null; },
    body: { appendChild() {} },
    addEventListener() {},
    ...documentOverrides,
  };
  const context = vm.createContext({
    window: windowObj,
    self: windowObj,
    document: documentObj,
    console,
    URL,
    Blob,
    Map,
    Set,
    Promise,
    setTimeout,
    clearTimeout,
  });
  windowObj.window = windowObj;
  windowObj.document = documentObj;
  vm.runInContext(
    source.replace(
      /^[ \t]*window\.appChatExport = \{/m,
      '    window.__testExport = { buildExportEntry, getVersionedExportAssetUrl };\n    window.appChatExport = {',
    ),
    context,
    { filename: 'static/app/app-chat-export.js' },
  );
  return { api: windowObj.appChatExport, internal: windowObj.__testExport };
}

test('chat export preview inherits the shell slot version, including grouped fallback slots', () => {
  const asset = '/static/js/window_controls.js';
  const current = loadChatExport([], { currentScript: { src: '/static/dist/app-shell/init.js?v=one' } });
  assert.equal(current.internal.getVersionedExportAssetUrl(asset), asset + '?v=one');
  const fallback = loadChatExport([], {
    querySelectorAll() {
      return [
        { src: '/static/dist/app-shell/init.js?v=unrelated', getAttribute: () => 'app-chat-export-other' },
        { src: '/static/dist/app-shell/init.js?v=two', getAttribute: () => 'app-chat-export, app-chat-sync' },
      ];
    },
  });
  assert.equal(fallback.internal.getVersionedExportAssetUrl(asset + '?mode=chat'), asset + '?mode=chat&v=two');
  assert.equal(loadChatExport([]).internal.getVersionedExportAssetUrl(asset), asset);
});

test('app-chat-export formats sticker blocks for Markdown, plain text, and image descriptors', () => {
  const stickerMsg = {
    id: 'user-sticker-1',
    role: 'user',
    author: 'You',
    time: '12:00',
    status: 'sent',
    blocks: [
      {
        type: 'sticker',
        stickerId: 'builtin-cat-happy',
        url: '/api/stickers/builtin-cat-happy/file',
        label: '开心转圈',
        description: '一只开心转圈的白猫',
      },
    ],
  };
  const { api, internal } = loadChatExport([stickerMsg]);
  assert.ok(api, 'window.appChatExport should initialize');
  const entry = internal.buildExportEntry(stickerMsg);
  assert.equal(entry.textContent, '[Sticker: 开心转圈]');
  assert.equal(entry.markdownContent, '![Sticker: 开心转圈](http://127.0.0.1:48911/api/stickers/builtin-cat-happy/file)');
  assert.equal(entry.mediaDescriptors.length, 1);
  assert.equal(entry.mediaDescriptors[0].isSticker, true);
  assert.equal(entry.mediaDescriptors[0].source, '/api/stickers/builtin-cat-happy/file');

  // Trailing backslash in sticker label is escaped so Markdown image syntax stays valid
  const backslashEntry = internal.buildExportEntry({
    id: 'm-sticker-2',
    role: 'user',
    author: 'Me',
    time: '12:01',
    blocks: [
      {
        type: 'sticker',
        stickerId: 'sticker-bs',
        url: '/api/stickers/sticker-bs/file',
        label: 'cat\\',
      },
    ],
  });
  assert.equal(backslashEntry.markdownContent, '![Sticker: cat\\\\](http://127.0.0.1:48911/api/stickers/sticker-bs/file)');
});

test('app-chat-adapter upserts optimistic user sticker messages and preserves custom sticker blocks on visit lines', () => {
  const source = flatDomainScript('static/app/app-chat-adapter.js');
  const messages = [];
  const host = {
    getState() { return { messages: messages.slice() }; },
    appendMessage(msg) {
      messages.push(msg);
      return msg.id;
    },
    updateMessage(id, patch) {
      const idx = messages.findIndex(m => m.id === id);
      if (idx >= 0) messages[idx] = Object.assign({}, messages[idx], patch);
    },
    removeMessage(id) {
      const idx = messages.findIndex(m => m.id === id);
      if (idx >= 0) messages.splice(idx, 1);
    },
  };
  const windowObj = {
    location: { pathname: '/', search: '', origin: 'http://127.0.0.1:48911' },
    reactChatWindowHost: host,
    appChat: {},
    appState: {},
    lanlan_config: { lanlan_name: 'Yui' },
    getCurrentTimeString() { return '12:00:00'; },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
  };
  const documentObj = {
    readyState: 'complete',
    body: { classList: { add() {}, contains() { return false; } } },
    getElementById() { return null; },
    addEventListener() {},
  };
  const context = vm.createContext({
    window: windowObj,
    self: windowObj,
    document: documentObj,
    console,
    setTimeout() { return 0; },
    clearTimeout() {},
    CustomEvent: class CustomEvent { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
  });
  windowObj.window = windowObj;
  windowObj.document = documentObj;
  vm.runInContext(source, context, { filename: 'static/app/app-chat-adapter.js' });

  // First click creates optimistic sticker message
  windowObj.appChat.upsertReactUserStickerMessage({
    messageId: 'user-sticker-burst-1',
    items: [
      { id: 'builtin-cat-happy', url: '/api/stickers/builtin-cat-happy/file', label: '开心转圈' },
    ],
  });
  assert.equal(messages.length, 1);
  assert.equal(messages[0].blocks.length, 1);
  assert.equal(messages[0].blocks[0].type, 'sticker');
  assert.equal(messages[0].status, 'sending');

  // Second click merges in place into the same bubble
  windowObj.appChat.upsertReactUserStickerMessage({
    messageId: 'user-sticker-burst-1',
    items: [
      { id: 'builtin-cat-happy', url: '/api/stickers/builtin-cat-happy/file', label: '开心转圈' },
      { id: 'builtin-cat-calm', url: '/api/stickers/builtin-cat-calm/file', label: '淡定看着' },
    ],
  });
  assert.equal(messages.length, 1);
  assert.equal(messages[0].blocks.length, 2);
  assert.equal(messages[0].blocks[1].stickerId, 'builtin-cat-calm');

  // renderVisitLine preserves custom sticker blocks when claiming echoed sticker bubble
  windowObj.appChat.renderVisitLine({
    messageId: 'visit-local-s1',
    speaker: { self: true, kind: 'human' },
    author: 'Me → Yui',
    text: '[Sticker: 开心转圈]',
    blocks: [
      { type: 'sticker', stickerId: 'builtin-cat-happy', url: '/api/stickers/builtin-cat-happy/file', label: '开心转圈' },
    ],
  });
  const visitMsg = messages.find(m => m.id === 'visit-local-s1');
  assert.ok(visitMsg);
  assert.equal(visitMsg.status, 'sent');
  assert.equal(visitMsg.blocks[0].type, 'sticker');
  assert.equal(visitMsg.blocks[0].stickerId, 'builtin-cat-happy');
});

test('emote_maker exposes one-click save-to-stickers button targeting /api/stickers without trailing slash', () => {
  const html = readRepo('templates/emote_maker.html');
  const js = readRepo('static/js/emote_maker.js');
  assert.match(html, /id="save-sticker-btn"[^>]*nk-btn--secondary/);
  assert.match(html, /data-i18n="emoteMaker\.saveToStickers"/);
  assert.match(js, /fetch\(['"]\/api\/stickers['"]/);
  assert.doesNotMatch(js, /fetch\(['"]\/api\/stickers\/['"]/);
  assert.match(js, /neko-user-stickers-sync/);
  assert.match(js, /stickerSaveInFlight/);
  assert.match(js, /sticker_limit_reached/);
  assert.match(js, /!data \|\| data\.ok !== true \|\| !data\.item/);
  assert.match(js, /interpolate\(t\('emoteMaker\.saveToStickersSuccessNamed'\),\s*\{\s*label\s*\}\)/);
});

test('visit-chat captures recipient when creating optimistic sticker bubbles and uses it on submit', () => {
  const js = readRepo('frontend/app-shell/src/chat-host/visit-chat-messages.ts');
  assert.match(js, /pendingStickerRecipients\.set\(messageId,\s*capturedRecipient\)/);
  assert.match(js, /var capturedRecipient = pendingStickerRecipients\.get\(messageId\) \|\| session\.visit\.recipient;/);
  assert.match(js, /source:\s*'neko_visit:'\s*\+\s*targetRecipient/);
});
