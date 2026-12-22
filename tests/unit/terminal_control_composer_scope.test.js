// Several browser tabs are separate terminals: one tab's composer state
// (goodbye, voice, cat chat) broadcast for its own windows must not hide or
// drive another tab's composer. The desktop shell's windows are one terminal
// and keep sharing. Runs the real app-terminal-control.js and
// app-interpage/composer-voice-sync.js, two pages on one fake channel.
const test = require('node:test');
const assert = require('node:assert/strict');
const { foundationScript } = require('../frontend/foundation-source.cjs');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const { runMigratedPartInContext } = require(path.join(ROOT, 'static', 'app-part-test-utils.cjs'));
const CONTROL = foundationScript('app-terminal-control');

function channel() {
  const pages = [];
  return {
    pages,
    // BroadcastChannel delivers to every other page, never back to the sender.
    post(from, message) {
      const copy = JSON.parse(JSON.stringify(message));
      pages.filter((page) => page !== from).forEach((page) => page.deliver(copy));
    },
  };
}

function page(bus, { pathname = '/', multiWindow = false, withControl = true } = {}) {
  const storage = new Map();
  const host = { goodbyeHidden: [], composerHidden: [] };
  const events = [];
  const window = {
    location: { pathname, href: 'http://127.0.0.1' + pathname },
    sessionStorage: {
      getItem: (key) => (storage.has(key) ? storage.get(key) : null),
      setItem: (key, value) => storage.set(key, String(value)),
    },
    appState: { lanlan_name: 'Lan', socket: null },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent(event) { events.push(event); return true; },
    reactChatWindowHost: {
      setGoodbyeComposerHidden: (hidden) => host.goodbyeHidden.push(hidden),
      setComposerHidden: (hidden) => host.composerHidden.push(hidden),
    },
  };
  if (multiWindow) window.__NEKO_MULTI_WINDOW__ = true;
  const context = {
    window,
    document: {
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
      removeEventListener() {},
      documentElement: { classList: { add() {}, remove() {}, contains: () => false } },
    },
    WebSocket: { OPEN: 1 },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    setTimeout: () => 0,
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
    Promise,
    URL,
  };
  vm.createContext(context);
  if (withControl) vm.runInContext(CONTROL, context, { filename: 'app-terminal-control.js' });
  const syncMod = runMigratedPartInContext(
    'static/app/app-interpage/composer-voice-sync.js',
    context,
    { repoRoot: ROOT },
  );
  const I = { S: window.appState };
  syncMod.initComposerVoiceSync(I);
  const self = {
    window,
    I,
    host,
    events,
    // The real page's channel handler (guide-message-relay.js) routes these
    // actions to the two handlers below.
    deliver(message) {
      if (message.action === 'voice_chat_active' || message.action === 'request_voice_chat_active') {
        I.handleVoiceChatComposerHiddenMessage(message);
      } else {
        I.handleGoodbyeChatComposerHiddenMessage(message, 'broadcast');
      }
    },
  };
  I.nekoBroadcastChannel = { postMessage: (message) => bus.post(self, message) };
  I.postInterpageMessage = (message) => { bus.post(self, message); return true; };
  I.isStandaloneChatPage = () => /^\/chat/.test(pathname);
  bus.pages.push(self);
  return self;
}

test('a tab turning into the cat leaves another tab composer alone', () => {
  const bus = channel();
  const a = page(bus);
  const b = page(bus);
  a.I.postGoodbyeChatComposerHiddenState(true, 'goodbye');
  assert.deepEqual(a.host.goodbyeHidden, [true]);  // its own composer, as before
  assert.deepEqual(b.host.goodbyeHidden, []);
  a.I.postGoodbyeChatComposerHiddenState(false, 'return');
  assert.deepEqual(b.host.goodbyeHidden, []);
});

test('another tab voice chat or cat chat does not reach this tab', () => {
  const bus = channel();
  const a = page(bus);
  const b = page(bus, { pathname: '/chat' });
  a.I.syncVoiceChatComposerHidden(true);
  assert.deepEqual(b.host.composerHidden, []);
  // A /chat tab's cat-chat text is not handed to another tab's cat.
  b.I.postCatLocalTextSubmit({ text: 'hi', requestId: 'r1', enteredAt: 1 });
  assert.equal(a.events.filter((e) => e.type === 'neko:cat-local-chat-submit-request').length, 0);
});

test('the desktop shell windows of one terminal keep sharing the composer state', () => {
  const bus = channel();
  const pet = page(bus, { multiWindow: true });
  const chat = page(bus, { pathname: '/chat', multiWindow: true });
  pet.I.postGoodbyeChatComposerHiddenState(true, 'goodbye');
  assert.deepEqual(chat.host.goodbyeHidden, [true]);
  pet.I.syncVoiceChatComposerHidden(true);
  assert.deepEqual(chat.host.composerHidden, [true]);
  chat.I.postCatLocalTextSubmit({ text: 'hi', requestId: 'r1', enteredAt: 1 });
  assert.equal(pet.events.filter((e) => e.type === 'neko:cat-local-chat-submit-request').length, 1);
});

test('a page that is not a terminal still reaches the tabs', () => {
  // No terminal module there (no stamp): its messages are applied as before.
  const bus = channel();
  const other = page(bus, { withControl: false });
  const b = page(bus);
  other.I.postGoodbyeChatComposerHiddenState(true, 'goodbye');
  assert.deepEqual(b.host.goodbyeHidden, [true]);
});
