const { readWebSocketSource } = require('../support/websocket-source.cjs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const base = path.join(__dirname, '../../static/app/app-react-chat-window');
const { chatHostContext, runMigratedPartInContext } = require(path.join(__dirname, '../../static/app-part-test-utils.cjs'));
const adapterSources = ['app-chat-text-utils.js', 'app-chat-adapter.js']
  .map(file => flatDomainScript(path.join(base, '..', file)));
const flush = () => new Promise(resolve => setImmediate(resolve));

class TestNode {}

function fixture({ withAdapter = false, withPreview = false, electron = true, logger = console } = {}) {
  const calls = [];
  const events = [];
  let header = null;
  const listeners = new Map();
  const timers = new Map();
  let timerId = 0;
  const I = {
    _sortKeySeq: 0,
    state: { messages: [], _galgameRequestSeq: 0, viewProps: {} },
    renderWindow() {},
    getCurrentChatSurfaceMode() { return 'compact'; },
    getCurrentCompactChatState() { return 'default'; },
    isCatLocalChatActive() { return false; },
  };
  const window = {
    appState: { lanlan_name: 'Neko' },
    addEventListener(type, listener) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(listener);
    },
    dispatchEvent(event) {
      events.push(event);
      for (const listener of listeners.get(event.type) || []) listener(event);
      return true;
    },
    _lastSubmittedRequestId: 'test-request',
    nekoLocalMutationSecurity: { async getMutationHeaders() { return { 'X-CSRF-Token': 'test-csrf' }; } },
  };
  const ctx = vm.createContext({
    window, console: logger, Date, AbortController,
    Node: TestNode,
    document: { addEventListener() {}, documentElement: { dataset: {} } },
    CustomEvent: class { constructor(type, options = {}) { this.type = type; this.detail = options.detail; } },
    setTimeout(fn) { const id = ++timerId; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
    fetch(url, options) {
      return new Promise((resolve, reject) => {
        calls.push({ url, options, body: JSON.parse(options.body), resolve, reject });
      });
    },
  });
  chatHostContext(ctx, I);
  runMigratedPartInContext('static/app/app-react-chat-window/geometry-and-messages.js', ctx).initGeometryAndMessages();
  runMigratedPartInContext('static/app/app-react-chat-window/message-bundle-actions-and-prompts.js', ctx).initMessageBundleActionsAndPrompts();
  I.renderWindow = () => {};
  I.invalidatePendingGalgameRequest = () => false;
  if (withAdapter) {
    window.reactChatWindowHost = I;
    window.mergeMessagesEnabled = true;
    window._nekoAssistantTurnId = 'turn-1';
    for (const source of adapterSources) vm.runInContext(source, ctx);
  }
  if (withPreview) {
    const shell = { classList: { contains: () => false }, toggleAttribute() {}, dataset: {} };
    const handlers = new Map();
    header = {
      handlers,
      addEventListener(type, listener) { handlers.set(type, listener); },
      matches: () => true,
      contains: target => target?.ball === true,
      setAttribute() {},
      removeAttribute() {},
      getBoundingClientRect: () => ({ left: 0, top: 100, right: 40, bottom: 140 }),
    };
    Object.assign(I, {
      minimized: true,
      getShell: () => shell,
      getHeader: () => header,
      getI18nText: (_, fallback) => fallback,
      isElectronChatWindow: () => electron,
      getOverlay: () => ({ hidden: false, appendChild() {} }),
      isYuiGuideDragLocked: () => false,
      dispatchHostEvent: (type, detail) => events.push({ type, detail }),
    });
    Object.assign(window, { setTimeout: ctx.setTimeout, clearTimeout: ctx.clearTimeout });
    window.createNekoMinimizedMessageView = ({ onGesture }) => {
      let open = false;
      const view = {
        opens: 0,
        frame: { dataset: {}, style: { setProperty() {} }, offsetWidth: 100, offsetHeight: 50, setAttribute() {}, contains: () => false },
        isOpen: () => open,
        setOpen(next) { if (next && !open) view.opens += 1; open = next; return Promise.resolve(true); },
        update() {},
        observeLayout() {},
        preferredHeight: () => 50,
        setPlacement() {},
        fitWidth() {},
        syncCopyOverflow() {},
        escape() { if (open) onGesture('dismiss'); },
      };
      window.previewView = view;
      return view;
    };
    runMigratedPartInContext('static/app/app-react-chat-window/minimized-message-preview.js', ctx).initMinimizedMessagePreview();
  }
  return { I, window, calls, events, header, node: () => new TestNode(), expire() { for (const fn of [...timers.values()]) fn(); } };
}

test('host reports an empty completed message and keeps an empty streaming placeholder', () => {
  const warnings = [];
  const { I } = fixture({ logger: { ...console, warn: (...args) => warnings.push(args) } });

  assert.equal(I.appendMessage({ id: 'empty', role: 'assistant' }), null);
  assert.equal(I.state.messages.length, 0);
  assert.equal(warnings.length, 1);
  assert.equal(warnings[0][1].id, 'empty');

  const pending = I.appendMessage(message('pending', { role: 'assistant', status: 'streaming', blocks: [] }));
  assert.equal(pending.id, 'pending');
  const updated = I.updateMessage('pending', { blocks: [{ type: 'text', text: 'First reply block' }] });
  assert.equal(updated.blocks[0].text, 'First reply block');

  const actionOnly = I.appendMessage(message('action', {
    blocks: [], actions: [{ id: 'continue', action: 'continue', label: 'Continue' }],
  }));
  assert.equal(actionOnly.id, 'action');
  assert.equal(warnings.length, 1);
});

test('host removes an empty placeholder that finishes without content', () => {
  const warnings = [];
  const { I } = fixture({ logger: { ...console, warn: (...args) => warnings.push(args) } });
  I.appendMessage(message('pending', { role: 'assistant', status: 'streaming', blocks: [] }));

  assert.equal(I.updateMessage('pending', { status: 'sent' }), null);
  assert.equal(I.state.messages.length, 0);
  assert.equal(warnings.length, 1);
  assert.equal(warnings[0][1].id, 'pending');
});

test('history restore reports an empty saved message and keeps a live placeholder', () => {
  const warnings = [];
  const { I, window, events } = fixture({ logger: { ...console, warn: (...args) => warnings.push(args) } });
  I.appendMessage(message('live', { role: 'assistant', turnId: 'live-turn', status: 'streaming', blocks: [] }));
  window.currentTurnAssistantBubbles = [{ dataset: { reactChatMessageId: 'live' } }];

  I.restoreChatHistory({ updatedAt: 50, messages: [
    { id: 'legacy-empty', role: 'assistant', status: 'sent' },
    message('saved-reply', { role: 'assistant' }),
  ] });

  assert.equal(I.state.messages.some(row => row.id === 'legacy-empty'), false);
  assert.equal(I.state.messages.find(row => row.id === 'live').status, 'streaming');
  assert.equal(I.state.messages.find(row => row.id === 'saved-reply').blocks.length, 1);
  assert.equal(events.at(-1).detail.restoredReplyKeys.includes('message:legacy-empty'), false);
  assert.equal(warnings.length, 1);
  assert.equal(warnings[0][1].id, 'legacy-empty');
});

test('a saved message without blocks can be matched with its live reply', () => {
  const { I, window } = fixture();
  I.appendMessage(message('live', { role: 'assistant', turnId: 'live-turn', status: 'streaming' }));
  window.currentTurnAssistantBubbles = [{ dataset: { reactChatMessageId: 'live' } }];

  I.restoreChatHistory({ updatedAt: 50, messages: [{ id: 'live', role: 'assistant', sortKey: 1 }] });

  assert.equal(I.state.messages.length, 1);
  assert.equal(I.state.messages[0].blocks.length, 1);
  assert.equal(I.state.messages[0].status, 'streaming');
});

test('host replacement distinguishes an empty reset from an ordinary snapshot', () => {
  const { I, events } = fixture();
  I.setMessages([message()]);
  assert.equal(events.at(-1).type, 'react-chat-window:messages-replaced');
  assert.equal(events.at(-1).detail.conversationReset, false);
  I.setMessages([]);
  assert.equal(events.at(-1).detail.conversationReset, true);
  I.clearMessages();
  assert.equal(events.at(-1).type, 'react-chat-window:messages-cleared');
});

test('a history restore without a preview leaves the next live reply unread', () => {
  for (const messages of [[], [message()], [message('hidden', { role: 'assistant', turnId: 'old-turn' })]]) {
    const { I, events } = fixture({ withPreview: true });
    I.handleMinimizedChatMessageChange(null);
    I.restoreChatHistory({ updatedAt: 50, messages });
    // React does not report null again when the restored history has no visible reply.
    I.handleMinimizedChatMessageChange({ key: 'turn:new-turn', text: 'New reply' });
    assert.equal(events.at(-1).detail.message.unread, true);
  }
});

test('history restore only marks replies from the snapshot read', () => {
  const snapshot = { updatedAt: 50, messages: [message('saved-reply', { role: 'assistant', createdAt: 20, sortKey: 20 })] };
  const restored = fixture({ withPreview: true });
  restored.I.restoreChatHistory(snapshot);
  restored.I.handleMinimizedChatMessageChange({ key: 'message:saved-reply', text: 'Saved reply' });
  assert.equal(restored.events.at(-1).detail.message.unread, false);

  const withLiveReply = fixture({ withPreview: true });
  withLiveReply.I.appendMessage(message('live-reply', { role: 'assistant', turnId: 'live-turn', createdAt: 60, sortKey: 60 }));
  withLiveReply.I.restoreChatHistory(snapshot);
  assert.deepEqual(Array.from(withLiveReply.I.state.messages, row => row.id), ['saved-reply', 'live-reply']);
  withLiveReply.I.handleMinimizedChatMessageChange({ key: 'turn:live-turn', text: 'Live reply' });
  assert.equal(withLiveReply.events.at(-1).detail.message.unread, true);
});

test('a restored reply replaces an existing preview without showing a new-message indicator', () => {
  const { I, events } = fixture({ withPreview: true });
  I.handleMinimizedChatMessageChange({ key: 'turn:old-turn', text: 'Existing reply' });
  assert.equal(events.at(-1).detail.message.unread, true);

  I.restoreChatHistory({ updatedAt: 50, messages: [message('saved', { role: 'assistant', turnId: 'saved-turn' })] });
  I.handleMinimizedChatMessageChange({ key: 'turn:old-turn', text: 'Existing reply, continued' });
  assert.equal(events.at(-1).detail.message.unread, true);
  I.handleMinimizedChatMessageChange({ key: 'turn:saved-turn', text: 'Restored reply' });
  assert.equal(events.at(-1).detail.message.unread, false);
});

test('a withdrawn reply does not resurface the earlier read reply as new', () => {
  const { I, window, events } = fixture({ withPreview: true });
  const read = key => window.dispatchEvent({ type: 'react-chat-window:minimized-message-preview-read', detail: { key } });
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Earlier reply' });
  read('turn:W');
  assert.equal(events.at(-1).detail.message.unread, false);
  I.handleMinimizedChatMessageChange({ key: 'turn:X', text: 'Streaming reply' });
  assert.equal(events.at(-1).detail.message.unread, true);
  read('turn:X');
  assert.equal(events.at(-1).detail.message.unread, false);
  // response_discarded removes X; React reports W again.
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Earlier reply' });
  assert.equal(events.at(-1).detail.message.unread, false);
  I.handleMinimizedChatMessageChange({ key: 'turn:Y', text: 'Next reply' });
  assert.equal(events.at(-1).detail.message.unread, true);
});

test('a restored reply stays read when a newer restored reply is withdrawn', () => {
  const { I, events } = fixture({ withPreview: true });
  I.restoreChatHistory({ updatedAt: 50, messages: [
    message('saved-a', { role: 'assistant', turnId: 'turn-a', createdAt: 10, sortKey: 10 }),
    message('saved-b', { role: 'assistant', turnId: 'turn-b', createdAt: 20, sortKey: 20 }),
  ] });
  I.handleMinimizedChatMessageChange({ key: 'turn:turn-b', text: 'Restored B' });
  assert.equal(events.at(-1).detail.message.unread, false);
  // B is withdrawn; React falls back to A.
  I.handleMinimizedChatMessageChange({ key: 'turn:turn-a', text: 'Restored A' });
  assert.equal(events.at(-1).detail.message.unread, false);
  I.handleMinimizedChatMessageChange({ key: 'turn:live-turn', text: 'Live reply' });
  assert.equal(events.at(-1).detail.message.unread, true);
});

test('the read-reply memory keeps only the most recent replies', () => {
  const { I, window, events } = fixture({ withPreview: true });
  const show = key => I.handleMinimizedChatMessageChange({ key, text: key });
  for (let index = 0; index <= 20; index += 1) {
    show(`turn:${index}`);
    window.dispatchEvent({ type: 'react-chat-window:minimized-message-preview-read', detail: { key: `turn:${index}` } });
  }
  show('turn:20');
  assert.equal(events.at(-1).detail.message.unread, false);
  show('turn:0');
  assert.equal(events.at(-1).detail.message.unread, true);
});

test('a keyboard-pinned desktop preview leaves the pin decision to the shell and still dismisses on outside press', () => {
  const { I, window, events, header } = fixture({ withPreview: true });
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Reply' });
  const gestures = () => events.filter(event => event.type === 'minimized-message-preview-gesture').map(event => event.detail.gesture);
  header.handlers.get('focus')();
  header.handlers.get('pointerenter')({ pointerType: 'mouse', buttons: 0 });
  header.handlers.get('pointerleave')({ pointerType: 'mouse' });
  // The shell ignores `leave` while pinned; the page keeps the request so an outside press dismisses it.
  assert.deepEqual(gestures(), ['pin', 'hover', 'leave']);
  window.dispatchEvent({ type: 'react-chat-window:closed' });
  assert.deepEqual(gestures(), ['pin', 'hover', 'leave', 'dismiss']);

  header.handlers.get('pointerenter')({ pointerType: 'mouse', buttons: 0 });
  header.handlers.get('pointerleave')({ pointerType: 'mouse' });
  assert.deepEqual(gestures(), ['pin', 'hover', 'leave', 'dismiss', 'hover', 'leave']);
});

test('an outside press dismisses a pinned desktop preview after mouse leave', () => {
  const { I, window, events, header, node } = fixture({ withPreview: true });
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Reply' });
  const gestures = () => events.filter(event => event.type === 'minimized-message-preview-gesture').map(event => event.detail.gesture);
  header.handlers.get('focus')();
  header.handlers.get('pointerenter')({ pointerType: 'mouse', buttons: 0 });
  header.handlers.get('pointerleave')({ pointerType: 'mouse' });
  window.dispatchEvent({ type: 'pointerdown', target: node(), pointerType: 'mouse', button: 0, isPrimary: true });
  assert.deepEqual(gestures(), ['pin', 'hover', 'leave', 'dismiss']);
});

test('a desktop touch long press pins the preview and ends the page drag without a click', () => {
  const { I, window, events, expire, node } = fixture({ withPreview: true });
  const stopDragCalls = [];
  I.stopDrag = options => stopDragCalls.push(options);
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Reply' });
  const ball = Object.assign(node(), { ball: true });
  window.dispatchEvent({ type: 'pointerdown', target: ball, pointerType: 'touch', pointerId: 1, isPrimary: true, clientX: 5, clientY: 5 });
  expire();
  const gestures = events.filter(event => event.type === 'minimized-message-preview-gesture').map(event => event.detail.gesture);
  assert.deepEqual(gestures, ['pin']);
  assert.deepEqual(stopDragCalls.map(options => options?.suppressClick), [true]);
});

test('Escape keeps a browser hover preview closed while the reply streams until the pointer re-enters', () => {
  const { I, window, header } = fixture({ withPreview: true, electron: false });
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Streaming' });
  header.handlers.get('pointerenter')({ pointerType: 'mouse', buttons: 0 });
  const view = window.previewView;
  assert.equal(view.isOpen(), true);
  window.dispatchEvent({ type: 'keydown', key: 'Escape' });
  assert.equal(view.isOpen(), false);
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Streaming, continued' });
  assert.equal(view.isOpen(), false);
  header.handlers.get('pointerleave')({ pointerType: 'mouse' });
  header.handlers.get('pointerenter')({ pointerType: 'mouse', buttons: 0 });
  assert.equal(view.isOpen(), true);
  assert.equal(view.opens, 2);
});

test('a hover preview still sends leave after the shell closed a pinned preview on its own', () => {
  const { I, events, header } = fixture({ withPreview: true });
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Reply' });
  const gestures = () => events.filter(event => event.type === 'minimized-message-preview-gesture').map(event => event.detail.gesture);
  header.handlers.get('focus')();
  // The preview's own close button / Esc closes it in the shell without notifying this page.
  header.handlers.get('pointerenter')({ pointerType: 'mouse', buttons: 0 });
  header.handlers.get('pointerleave')({ pointerType: 'mouse' });
  header.handlers.get('pointerenter')({ pointerType: 'mouse', buttons: 0 });
  header.handlers.get('pointerleave')({ pointerType: 'mouse' });
  assert.deepEqual(gestures(), ['pin', 'hover', 'leave', 'hover', 'leave']);
});

test('a withdrawn last reply dismisses a pinned desktop preview', () => {
  const { I, events, header } = fixture({ withPreview: true });
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Reply' });
  const gestures = () => events.filter(event => event.type === 'minimized-message-preview-gesture').map(event => event.detail.gesture);
  header.handlers.get('focus')();
  I.handleMinimizedChatMessageChange(null);
  assert.deepEqual(gestures(), ['pin', 'dismiss']);
  I.handleMinimizedChatMessageChange({ key: 'turn:Y', text: 'Next reply' });
  header.handlers.get('pointerenter')({ pointerType: 'mouse', buttons: 0 });
  header.handlers.get('pointerleave')({ pointerType: 'mouse' });
  assert.deepEqual(gestures(), ['pin', 'dismiss', 'hover', 'leave']);
});

test('clearing the conversation forgets read reply keys', () => {
  for (const reset of [
    I => I.clearMessages(),
    I => I.setMessages([]),
  ]) {
    const { I, window, events } = fixture({ withPreview: true });
    I.handleMinimizedChatMessageChange({ key: 'turn:local-1', text: 'Reply' });
    window.dispatchEvent({ type: 'react-chat-window:minimized-message-preview-read', detail: { key: 'turn:local-1' } });
    assert.equal(events.filter(event => event.type === 'minimized-message-preview-change').at(-1).detail.message.unread, false);
    reset(I);
    I.handleMinimizedChatMessageChange({ key: 'turn:local-1', text: 'Reply after reload' });
    assert.equal(events.filter(event => event.type === 'minimized-message-preview-change').at(-1).detail.message.unread, true);
  }
});

test('a non-empty message replacement keeps read reply keys', () => {
  const { I, window, events } = fixture({ withPreview: true });
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Reply' });
  window.dispatchEvent({ type: 'react-chat-window:minimized-message-preview-read', detail: { key: 'turn:W' } });
  I.setMessages([message()]);
  assert.equal(events.at(-1).detail.conversationReset, false);
  I.handleMinimizedChatMessageChange({ key: 'turn:W', text: 'Reply' });
  assert.equal(events.filter(event => event.type === 'minimized-message-preview-change').at(-1).detail.message.unread, false);
});

test('restoring the same preview keeps its existing unread state', () => {
  const { I, events } = fixture({ withPreview: true });
  I.handleMinimizedChatMessageChange({ key: 'turn:live-turn', text: 'Live reply' });
  I.restoreChatHistory({ updatedAt: 50, messages: [message('live', { role: 'assistant', turnId: 'live-turn' })] });
  I.handleMinimizedChatMessageChange({ key: 'turn:live-turn', text: 'Live reply, continued' });
  assert.equal(events.at(-1).detail.message.unread, true);
});

test('desktop history restore keeps the destination streaming bubble and newer local messages', () => {
  const { I, window, events } = fixture({ withAdapter: true });
  const live = message('local-reply', {
    role: 'assistant', status: 'streaming', turnId: 'turn-1', createdAt: 20, sortKey: 20,
    blocks: [{ type: 'text', text: 'Partial' }],
  });
  I.setMessages([
    message('stale', { createdAt: 5, sortKey: 5 }),
    live,
    message('new-local', { role: 'assistant', status: 'streaming', turnId: 'turn-2', createdAt: 30, sortKey: 40 }),
  ]);
  window.currentTurnAssistantBubbles = [{ dataset: { reactChatMessageId: live.id } }];
  window.currentAssistantMessage = window.currentTurnAssistantBubbles[0];
  window._assistantTurnFullText = 'Partial';

  I.restoreChatHistory({ updatedAt: 50, handoffStartedAt: 30, messages: [
    message('saved-user', { createdAt: 10, sortKey: 10 }),
    { ...live, id: 'other-window-reply', blocks: [{ type: 'text', text: 'Partial response' }] },
  ] });

  assert.deepEqual(Array.from(I.state.messages, row => row.id), ['saved-user', 'local-reply', 'new-local']);
  assert.equal(I.state.messages[1].blocks[0].text, 'Partial response');
  assert.equal(I.state.messages[1].status, 'streaming');
  assert.equal(events.at(-1).type, 'react-chat-window:messages-replaced');
  assert.equal(events.at(-1).detail.historyRestore, true);
  assert.equal(events.at(-1).detail.conversationReset, false);
  assert.deepEqual(Array.from(events.at(-1).detail.streamingTurnIds), ['turn-1', 'turn-2']);
  window.appendMessage(' res', 'assistant', false);
  assert.equal(I.state.messages[1].blocks[0].text, 'Partial response');
  window.appendMessage('ponse continued', 'assistant', false);
  assert.equal(I.state.messages[1].id, live.id);
  assert.equal(I.state.messages[1].blocks[0].text, 'Partial response continued');
  assert.equal(I.updateMessage('new-local', { status: 'sent' }).status, 'sent');
});

test('desktop history restore keeps saved attachments and the longer local text across a live continuation', () => {
  const { I, window } = fixture({ withAdapter: true });
  window.appendMessage('Local reply', 'assistant', true);
  const live = I.state.messages[0];
  const image = { type: 'image', url: 'https://example.test/reply.png' };
  I.restoreChatHistory({ updatedAt: Date.now(), messages: [
    { ...live, blocks: [{ type: 'text', text: 'Local' }, image] },
  ] });
  assert.equal(I.state.messages[0].blocks[0].text, 'Local reply');
  assert.equal(I.state.messages[0].blocks[1].url, image.url);
  window.appendMessage(' continues', 'assistant', false);
  assert.equal(I.state.messages[0].id, live.id);
  assert.equal(I.state.messages[0].blocks[0].text, 'Local reply continues');
  assert.equal(I.state.messages[0].blocks[1].url, image.url);

  const link = { type: 'link', label: 'Source', url: 'https://example.test/source' };
  I.updateMessage(live.id, { status: 'streaming', blocks: [I.state.messages[0].blocks[0], link] });
  assert.deepEqual(Array.from(I.state.messages[0].blocks, block => block.type), ['text', 'link']);
  window.appendMessage(' again', 'assistant', false);
  assert.equal(I.state.messages[0].blocks[0].text, 'Local reply continues again');
  assert.equal(I.state.messages[0].blocks[1].url, link.url);

  I.updateMessage(live.id, { status: 'streaming', blocks: [I.state.messages[0].blocks[0]] });
  assert.equal(I.state.messages[0].blocks.length, 1);
});

test('a partial music command cannot overwrite the longer text restored during streaming', () => {
  const { I, window } = fixture({ withAdapter: true });
  window.appendMessage('Hello', 'assistant', true);
  const live = I.state.messages[0];
  I.restoreChatHistory({ updatedAt: Date.now(), messages: [
    { ...live, blocks: [{ type: 'text', text: 'Hello world' }] },
  ] });
  window.appendMessage(' [pla', 'assistant', false);
  assert.equal(I.state.messages[0].blocks[0].text, 'Hello world');
  window.appendMessage('y_music:Song]', 'assistant', false);
  assert.equal(I.state.messages[0].blocks[0].text, 'Hello world');
  window.appendMessage('world', 'assistant', false);
  window.appendMessage(' [pla', 'assistant', false);
  assert.equal(I.state.messages[0].blocks[0].text, 'Hello world [pla');
  window.appendMessage('nt]', 'assistant', false);
  assert.equal(I.state.messages[0].blocks[0].text, 'Hello world [plant]');
});

test('realistic structured streaming keeps the local text and restored attachment', () => {
  const { I, window } = fixture({ withAdapter: true });
  window.mergeMessagesEnabled = false;
  window.appendMessage('## Local heading', 'assistant', true);
  const live = I.state.messages[0];
  const image = { type: 'image', url: 'https://example.test/structured.png' };
  I.restoreChatHistory({ updatedAt: Date.now(), messages: [
    { ...live, blocks: [{ type: 'text', text: '## Other heading' }, image] },
  ] });
  window.appendMessage(' continued', 'assistant', false);
  assert.equal(I.state.messages[0].id, live.id);
  assert.equal(I.state.messages[0].blocks[0].text, '## Local heading continued');
  assert.equal(I.state.messages[0].blocks[1].url, image.url);
});

test('desktop history restore keeps distinct replies when a streaming prefix has multiple matches', () => {
  const { I, window } = fixture();
  window.mergeMessagesEnabled = true;
  const live = message('local-reply', {
    role: 'assistant', status: 'streaming', turnId: 'turn-1', createdAt: 20, sortKey: 20,
    blocks: [{ type: 'text', text: 'Hello again, friend' }],
  });
  I.setMessages([live]);
  window.currentTurnAssistantBubbles = [{ dataset: { reactChatMessageId: live.id } }];
  I.restoreChatHistory({ updatedAt: 30, messages: [
    { ...live, id: 'first-reply', sortKey: 10, blocks: [{ type: 'text', text: 'Hello' }] },
    { ...live, id: 'second-reply', sortKey: 15, blocks: [{ type: 'text', text: 'Hello again' }] },
  ] });

  assert.deepEqual(Array.from(I.state.messages, row => row.id), ['first-reply', 'second-reply', live.id]);
  assert.equal(I.state.messages[0].blocks[0].text, 'Hello');
  assert.equal(I.state.messages[1].blocks[0].text, 'Hello again');
  assert.equal(I.updateMessage(live.id, { status: 'sent' }).status, 'sent');
});

test('desktop history restore does not assign one saved prefix to either of two live replies', () => {
  const { I, window } = fixture();
  window.mergeMessagesEnabled = true;
  const live = ['Hello again', 'Hello there'].map((text, index) => message(`live-${index}`, {
    role: 'assistant', status: 'streaming', turnId: 'turn-1', createdAt: 20 + index, sortKey: 20 + index,
    blocks: [{ type: 'text', text }],
  }));
  I.setMessages(live);
  window.currentTurnAssistantBubbles = live.map(row => ({ dataset: { reactChatMessageId: row.id } }));
  I.restoreChatHistory({ updatedAt: 30, messages: [
    { ...live[0], id: 'saved', sortKey: 10, blocks: [{ type: 'text', text: 'Hello' }] },
  ] });
  assert.deepEqual(Array.from(I.state.messages, row => [row.id, row.blocks[0].text]), [
    ['saved', 'Hello'], ['live-0', 'Hello again'], ['live-1', 'Hello there'],
  ]);
});

test('desktop history restore keeps an unmatched live reply separate from a completed reply', () => {
  const { I, window } = fixture({ withAdapter: true });
  window.appendMessage('Hello again', 'assistant', true);
  const live = I.state.messages[0];
  I.restoreChatHistory({ updatedAt: live.createdAt + 10, messages: [
    { ...live, id: 'completed', sortKey: live.sortKey - 1, status: 'sent', blocks: [{ type: 'text', text: 'Hello' }] },
  ] });
  assert.deepEqual(Array.from(I.state.messages, row => row.id), ['completed', live.id]);
  window.appendMessage(', friend', 'assistant', false);
  assert.deepEqual(Array.from(I.state.messages, row => row.blocks[0].text), ['Hello', 'Hello again, friend']);
});

test('an empty desktop handoff keeps new local messages while an explicit reset discards older ones', () => {
  const { I, window } = fixture({ withAdapter: true });
  window.appendMessage('Already streaming', 'assistant', true);
  const live = I.state.messages[0];
  I.setMessages([
    { ...live, createdAt: 0, sortKey: 0 },
    message('during-handoff', { createdAt: 40, sortKey: 40 }),
    message('after-reset', { createdAt: 47, sortKey: 47 }),
  ]);
  I.restoreChatHistory({ updatedAt: 50, handoffStartedAt: 30, resetAt: 0, messages: [] });
  assert.deepEqual(Array.from(I.state.messages, row => row.id), [live.id, 'during-handoff', 'after-reset']);
  window.appendMessage(' continues', 'assistant', false);
  assert.equal(I.state.messages[0].blocks[0].text, 'Already streaming continues');
  I.restoreChatHistory({ updatedAt: 50, handoffStartedAt: 30, resetAt: 45, messages: [] });
  assert.deepEqual(Array.from(I.state.messages, row => row.id), ['after-reset']);
});

function message(id = 'user-1', extra = {}) {
  return { id, role: 'user', author: 'You', time: '10:00', status: 'sent',
    blocks: [{ type: 'text', text: `hello ${id}` }], ...extra };
}


const result = emoji => ({ emotion: 'happy', confidence: 0.9, reaction: { emoji, author: 'Neko' } });
test('reuses existing emotion result without any independent request and refreshes export', () => {
  const {I,window,calls}=fixture(); let refreshed; window.appChatExport={refreshMessageReaction(id){refreshed=id;}};
  I.appendMessage(message()); const target=window.captureMessageReactionTarget('test-request');
  I.appendMessage(message('next')); window.applyMessageReactionFromEmotion(target,result('🥰'));
  assert.equal(I.state.messages[0].reaction.emoji,'🥰'); assert.equal(I.state.messages[1].reaction,undefined);
  assert.equal(refreshed,'user-1'); assert.equal(calls.length,0);
  const snapshot=I.cloneMessage(I.state.messages[0]); snapshot.reaction.emoji='😊';
  assert.equal(I.state.messages[0].reaction.emoji,'🥰');
});
for(const mutate of [f=>f.I.clearMessages(),f=>f.I.setMessages([message()]),f=>f.I.removeMessage('user-1'),f=>f.I.updateMessage('user-1',{blocks:[{type:'text',text:'edited'}]}),f=>f.I.updateMessage('user-1',{status:'failed'}),f=>{f.window.appState.lanlan_name='Other';},f=>{f.I.isCatLocalChatActive=()=>true;}]) {
 test('stale emotion cannot update replaced, edited, failed or different session messages '+mutate.toString(),()=>{
  const f=fixture();f.I.appendMessage(message()); const target=f.window.captureMessageReactionTarget('test-request'); mutate(f);
  f.window.applyMessageReactionFromEmotion(target,result('🎉')); assert.ok(f.I.state.messages.every(m=>!m.reaction));
 });
}
test('restored, tutorial, image-only, failed and local chat messages are ineligible',()=>{
 const f=fixture();f.I.setMessages([message()]);assert.equal(f.window.captureMessageReactionTarget('test-request'),null);
 for(const m of [message('yui-guide-demo'),message('icebreaker-user-demo'),message('image',{blocks:[{type:'image',url:'/a'}]}),message('failed',{status:'failed'}),message('assistant',{role:'assistant'})]){
  f.I.appendMessage(m);assert.equal(f.window.captureMessageReactionTarget('test-request'),null);
 }
 f.I.isCatLocalChatActive=()=>true;f.I.appendMessage(message('local'));assert.equal(f.window.captureMessageReactionTarget('test-request'),null);assert.equal(f.calls.length,0);
});
test('sending waits for sent; null results never rearm on metadata updates',()=>{
 const f=fixture(); f.I.appendMessage(message('u',{status:'sending'}));assert.equal(f.window.captureMessageReactionTarget('test-request'),null);
 f.I.updateMessage('u',{status:'sent'});const target=f.window.captureMessageReactionTarget('test-request');assert.ok(target);
 f.window.applyMessageReactionFromEmotion(target,{emotion:'neutral',reaction:null});f.I.updateMessage('u',{time:'11:00'});
 assert.equal(f.window.captureMessageReactionTarget('test-request'),null);assert.equal(f.calls.length,0);
});
test('request identity mismatch never attaches a reply to a later user',()=>{
 const f=fixture();f.window._lastSubmittedRequestId='second';f.I.appendMessage(message());
 assert.equal(f.window.captureMessageReactionTarget('first'),null);
});
test('late voice transcripts never shift reactions onto the previous turn',()=>{
 const f=fixture();f.window._lastSubmittedRequestId=null;
 const first=f.window.captureMessageReactionTarget();
 f.I.appendMessage(message('v1',{blocks:[{type:'text',text:'I got the job!'}]}));
 const second=f.window.captureMessageReactionTarget();
 f.I.appendMessage(message('v2',{blocks:[{type:'text',text:'my cat is sick'}]}));
 f.window.applyMessageReactionFromEmotion(first,result('😊'));
 f.window.applyMessageReactionFromEmotion(second,result('😢'));
 assert.equal(first,null);assert.equal(second,null);
 assert.ok(f.I.state.messages.every(m=>!m.reaction));
});
test('an unidentified voice reply cannot consume an abandoned text candidate',()=>{
 const f=fixture();f.I.appendMessage(message('abandoned'));
 const target=f.window.captureMessageReactionTarget();
 f.window.applyMessageReactionFromEmotion(target,result('😢'));
 assert.equal(target,null);assert.equal(f.I.state.messages[0].reaction,undefined);
 // A later reply with the actual identity can still safely find its target.
 assert.equal(f.window.captureMessageReactionTarget('test-request').message.id,'abandoned');
});
for(const emoji of ['😊','😄','🥰','✨','🎉','😢','🥺','🤗','💧','😮','😲','👀','❗','😤','😠','💢','😾']) test('accepts configured candidate '+emoji,()=>{
 const f=fixture();f.I.appendMessage(message());f.window.applyMessageReactionFromEmotion(f.window.captureMessageReactionTarget('test-request'),result(emoji));assert.equal(f.I.state.messages[0].reaction.emoji,emoji);
});
// Owner decision D20: any one emoji, not only the configured candidates.
for(const emoji of ['🫠','😀','✨️','👍🏽','👩‍💻','🇯🇵','1️⃣']) test('accepts any single emoji '+emoji,()=>{
 const f=fixture();f.I.appendMessage(message());f.window.applyMessageReactionFromEmotion(f.window.captureMessageReactionTarget('test-request'),result(emoji));assert.equal(f.I.state.messages[0].reaction.emoji,emoji);
});
for(const r of [null,{error:'failed'},result('not-emoji'),result('A'),result('A\uFE0F'),result('\u{1F600}\u0301'),result('1'),result('1\uFE0F'),result('\u00a9'),result('\u2122'),result('😊😄'),result(' 😊'),result(''),{reaction:{emoji:'😊',author:'Other'}}]) test('invalid result is ignored '+JSON.stringify(r),()=>{
 const f=fixture();f.I.appendMessage(message());f.window.applyMessageReactionFromEmotion(f.window.captureMessageReactionTarget('test-request'),r);assert.equal(f.I.state.messages[0].reaction,undefined);
});

test('overlapping replies use request IDs captured when users send',()=>{
 const f=fixture();f.window._lastSubmittedRequestId='r1';f.I.appendMessage(message('u1'));
 f.window._lastSubmittedRequestId='r2';f.I.appendMessage(message('u2'));
 const first=f.window.captureMessageReactionTarget('r1'),second=f.window.captureMessageReactionTarget('r2');
 f.window.applyMessageReactionFromEmotion(second,result('😾'));f.window.applyMessageReactionFromEmotion(first,result('😊'));
 assert.deepEqual(Array.from(f.I.state.messages,m=>m.reaction.emoji),['😊','😾']);
});
test('overlapping optimistic sends retain identity through reversed completion',()=>{
 const f=fixture();f.window._lastSubmittedRequestId='r1';
 f.I.appendMessage(message('u1',{status:'sending'}));
 f.window._lastSubmittedRequestId='r2';f.I.appendMessage(message('u2',{status:'sending'}));
 assert.equal(f.window.captureMessageReactionTarget('r1'),null);
 f.I.updateMessage('u2',{status:'sent'});f.I.updateMessage('u1',{status:'sent'});
 const first=f.window.captureMessageReactionTarget('r1'),second=f.window.captureMessageReactionTarget('r2');
 assert.equal(first.message.id,'u1');assert.equal(second.message.id,'u2');
 f.window.applyMessageReactionFromEmotion(first,result('😊'));
 f.window.applyMessageReactionFromEmotion(second,result('😢'));
 assert.deepEqual(Array.from(f.I.state.messages,m=>m.reaction.emoji),['😊','😢']);
});
function finalizeFixture(analysis) {
 const websocket=readWebSocketSource();
 const source=websocket.slice(websocket.indexOf('    function finalizeAssistantTurn('),websocket.indexOf('    function ensureAssistantTurnStarted('));
 const timers=[];const applied=[];const S={messageReactionTarget:{id:'original'}};
 const window={
  _assistantTurnFullText:'reply',
  AssistantTurnPipeline:{
   getSnapshot:()=>({fullText:'reply',spokenText:'',spokenSplit:false}),
   getActiveBubble:()=>null,
  },
  analyzeEmotion:analysis,
  applyMessageReactionFromEmotion:(...args)=>applied.push(args),
  t:x=>x,
 };
 const context=vm.createContext({window,S,console,Node:{ELEMENT_NODE:1},Promise,setTimeout(fn,delay){timers.push({fn,delay});},emitAssistantLifecycleEvent(){}});
 vm.runInContext(source+';this.finalize=finalizeAssistantTurn;',context);
 return {context,timers,applied,S,window};
}
test('finalization calls emotion once and carries original target through delayed completion',async()=>{
 let resolve;let calls=0;const f=finalizeFixture(()=>{calls++;return new Promise(r=>resolve=r);});
 f.context.finalize('turn1');assert.equal(f.S.messageReactionTarget,null);f.timers.find(t=>t.delay===100).fn();
 f.S.messageReactionTarget={id:'next'};resolve(result('😊'));await flush();
 assert.equal(calls,1);assert.equal(f.applied[0][0].id,'original');
});
test('agent callback still analyzes avatar emotion but cannot react to a user',async()=>{
 const f=finalizeFixture(async()=>result('😊'));f.context.finalize('agent',{enableReactions:false});
 await f.timers.find(t=>t.delay===100).fn();assert.equal(f.applied[0][0],null);
});
test('emotion timeout ignores late response',async()=>{
 let resolve;const f=finalizeFixture(()=>new Promise(r=>resolve=r));f.context.finalize('turn');
 const pending=f.timers.find(t=>t.delay===100).fn();f.timers.find(t=>t.delay===5000).fn();await pending;
 resolve(result('😊'));await flush();assert.equal(f.applied.length,0);
});
test('a pending reaction is collected after the avatar emotion and attached to the original target',async()=>{
 let resolveReaction;const fetched=[];
 const f=finalizeFixture(async()=>({emotion:'happy',confidence:0.9,reaction:null,reaction_pending:'tok-1'}));
 f.window.fetchEmotionReaction=token=>{fetched.push(token);return new Promise(r=>resolveReaction=r);};
 f.context.finalize('turn1');await f.timers.find(t=>t.delay===100).fn();
 // The avatar result is applied first, without a reaction.
 assert.equal(f.applied.length,1);assert.equal(f.applied[0][1].reaction,null);assert.deepEqual(fetched,['tok-1']);
 resolveReaction({emoji:'🫠',author:'Neko'});await flush();
 assert.equal(f.applied.length,2);assert.equal(f.applied[1][0].id,'original');
 assert.deepEqual(f.applied[1][1].reaction,{emoji:'🫠',author:'Neko'});
});
test('a pending reaction is not collected without a reaction target',async()=>{
 const fetched=[];const f=finalizeFixture(async()=>({emotion:'happy',confidence:0.9,reaction:null,reaction_pending:'tok-2'}));
 f.window.fetchEmotionReaction=async token=>{fetched.push(token);return null;};
 f.context.finalize('agent',{enableReactions:false});await f.timers.find(t=>t.delay===100).fn();await flush();
 assert.deepEqual(fetched,[]);
});
test('emotion failure never creates a reaction',async()=>{
 const f=finalizeFixture(async()=>{throw new Error('offline');});f.context.finalize('turn');await f.timers.find(t=>t.delay===100).fn();assert.equal(f.applied.length,0);
});

for(const source of ['chat','voice','proactive','game_route']) test('turn-start associates user target only for chat/voice: '+source,()=>{
 const websocket=readWebSocketSource();
 const block=websocket.slice(websocket.indexOf('    function ensureAssistantTurnStarted('),websocket.indexOf('    function emitAssistantSpeechCancel('));
 let captured=null;const S={assistantTurnAwaitingBubble:true};const window={captureMessageReactionTarget(id){captured=id;return {id};}};
 const context=vm.createContext({S,window,Date,allocateAssistantTurnId:()=> 'turn',clearPendingAssistantTurnStart(){},logAssistantLifecycle(){},emitAssistantLifecycleEvent(){},normalizeAssistantTurnId:x=>x,resolveAssistantRequestId:x=>x});
 vm.runInContext(block+';this.start=ensureAssistantTurnStarted;',context);context.start('chunk','server',{source},'r1');
 assert.equal(captured,['chat','voice'].includes(source)?'r1':null);
});
