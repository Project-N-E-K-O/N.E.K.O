import React from 'react';
import { act, fireEvent } from '@testing-library/react';
import ReactDOM from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ChatWindowProps } from './App';
import * as chatStoreModule from './chat-store';
import { createChatStore, type ChatStore } from './chat-store';
import { chatMessageSchema, validateAndRepairMessage } from './message-schema';
import { mount, mountWithStore, StoreErrorBoundaryHost, unmount } from './mount';
import { useChatStoreSelector } from './useChatStore';

it('normalizes old and new drawer updates independently without reviving a stale request', () => {
  const legacy = { id: 'older-host', open: true };
  const drawer = { id: 'drawer', open: false };
  const store = createChatStore({ compactToolFanOpenRequest: legacy });
  const current = () => store.getSnapshot().extensions.avatarToolRequests;
  expect(current().compactToolDrawerOpenRequest).toEqual(legacy);
  expect(current().compactToolFanOpenRequest).toBeUndefined();
  store.patchExtensions({ avatarToolRequests: {
    compactToolDrawerOpenRequest: drawer, compactToolFanOpenRequest: legacy,
  } });
  expect(current().compactToolDrawerOpenRequest).toEqual(drawer);
  store.patchExtensions({ avatarToolRequests: { compactToolFanOpenRequest: legacy } });
  expect(current().compactToolDrawerOpenRequest).toEqual(legacy);
  store.patchExtensions({ avatarToolRequests: { compactToolDrawerOpenRequest: null, compactToolFanOpenRequest: legacy } });
  expect(current().compactToolDrawerOpenRequest).toBeNull();
  store.patchExtensions({ avatarToolRequests: { compactToolFanOpenRequest: null } });
  expect(current().compactToolDrawerOpenRequest).toBeNull();
});

const containers = new Set<HTMLElement>();

function makeContainer() {
  const container = document.createElement('div');
  document.body.appendChild(container);
  containers.add(container);
  return container;
}

function makeTextMessage(id: string, text: string, extra: Record<string, unknown> = {}) {
  return {
    id,
    role: 'assistant',
    author: 'Neko',
    time: '10:00',
    blocks: [{ type: 'text', text }],
    ...extra,
  };
}

afterEach(() => {
  for (const container of containers) {
    act(() => unmount(container));
    container.remove();
  }
  containers.clear();
  vi.restoreAllMocks();
});

describe('ChatStore ingress validation and WeakMap cache', () => {
  it('validates 100+ history messages in O(new/changed) safeParse calls and repairs bad blocks while keeping turnId', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const safeParseSpy = vi.spyOn(chatMessageSchema, 'safeParse');

    const history = Array.from({ length: 105 }, (_, i) =>
      makeTextMessage(`hist-${i}`, `history line ${i}`, { turnId: `turn-hist-${i}` }),
    );
    const store = createChatStore();

    store.ingestLegacyProps({ chatSurfaceMode: 'full', messages: history });
    expect(store.getSnapshot().messages).toHaveLength(105);
    expect(safeParseSpy).toHaveBeenCalledTimes(105);

    safeParseSpy.mockClear();

    // Simulate 50 streaming chunks where the 105 historical objects are untouched
    // and only the trailing streaming message object changes each chunk.
    for (let chunk = 1; chunk <= 50; chunk += 1) {
      const streamingMsg = makeTextMessage('stream-1', `chunk ${chunk}`, {
        status: chunk < 50 ? 'streaming' : 'sent',
        turnId: 'turn-stream-1',
      });
      store.ingestLegacyProps({
        chatSurfaceMode: 'full',
        messages: [...history, streamingMsg],
      });
    }

    expect(safeParseSpy).toHaveBeenCalledTimes(50);
    expect(store.getSnapshot().messages).toHaveLength(106);
    expect(store.getSnapshot().messages[105]?.turnId).toBe('turn-stream-1');

    // Now inject 1 message with a malformed block and a valid turnId while keeping
    // the previous 106 validated objects unchanged.
    safeParseSpy.mockClear();
    const secret = 'private-secret-that-must-not-appear';
    const mixedBadBlock = {
      ...makeTextMessage('mixed-turn-1', 'safe visible line', { turnId: 'turn-keep-me' }),
      blocks: [
        { type: 'text', text: 'safe visible line' },
        { type: 'image', url: '', alt: secret },
      ],
    };
    const stableStream = makeTextMessage('stream-final', 'final text', { turnId: 'turn-stream-1' });
    store.ingestLegacyProps({ chatSurfaceMode: 'full', messages: [...history, stableStream] });
    safeParseSpy.mockClear();

    store.ingestLegacyProps({
      chatSurfaceMode: 'full',
      messages: [...history, stableStream, mixedBadBlock],
    });

    // Only the single malformed message invokes chatMessageSchema.safeParse
    // (1 failed whole parse + 1 repaired parse = 2 calls, never O(106)).
    expect(safeParseSpy.mock.calls.length).toBeLessThanOrEqual(2);
    const repaired = store.getSnapshot().messages[store.getSnapshot().messages.length - 1];
    expect(repaired?.id).toBe('mixed-turn-1');
    expect(repaired?.turnId).toBe('turn-keep-me');
    expect(repaired?.blocks).toEqual([{ type: 'text', text: 'safe visible line' }]);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(warn.mock.calls)).not.toContain(secret);
    expect(JSON.stringify(warn.mock.calls)).not.toContain('safe visible line');

    // Re-ingesting the exact same unchanged list triggers 0 safeParse calls and no extra warning.
    safeParseSpy.mockClear();
    store.ingestLegacyProps({
      chatSurfaceMode: 'full',
      messages: [...history, stableStream, mixedBadBlock],
    });
    expect(safeParseSpy).toHaveBeenCalledTimes(0);
    expect(warn).toHaveBeenCalledTimes(1);
  });

  it('invalidates WeakMap cache via shallow fingerprint when raw message fields are mutated in place', () => {
    const safeParseSpy = vi.spyOn(chatMessageSchema, 'safeParse');
    const store = createChatStore();

    const mutable: Record<string, unknown> = makeTextMessage('mut-1', 'initial text', {
      status: 'streaming',
      avatarUrl: '/avatar-a.png',
      reaction: { emoji: '👍', author: 'Neko' },
      text: 'legacy-text-a',
      timestamp: 1000,
      reactions: ['a'],
    });

    store.ingestLegacyProps({ messages: [mutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);

    // Unchanged object hits WeakMap cache with 0 Zod safeParse calls.
    safeParseSpy.mockClear();
    store.ingestLegacyProps({ messages: [mutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(0);

    // 1. In-place status mutation must bust cache.
    mutable.status = 'sent';
    store.ingestLegacyProps({ messages: [mutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.status).toBe('sent');

    // 2. In-place avatarUrl mutation must bust cache.
    safeParseSpy.mockClear();
    mutable.avatarUrl = '/avatar-b.png';
    store.ingestLegacyProps({ messages: [mutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.avatarUrl).toBe('/avatar-b.png');

    // 3. In-place id mutation must bust cache.
    safeParseSpy.mockClear();
    mutable.id = 'mut-2';
    store.ingestLegacyProps({ messages: [mutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.id).toBe('mut-2');

    // 4. In-place blocks[0].text mutation must bust cache.
    safeParseSpy.mockClear();
    (mutable.blocks as Array<{ type: string; text: string }>)[0].text = 'mutated block text';
    store.ingestLegacyProps({ messages: [mutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.blocks[0]).toEqual({ type: 'text', text: 'mutated block text' });

    // 5. In-place blocks.push mutation must bust cache.
    safeParseSpy.mockClear();
    (mutable.blocks as Array<{ type: string; text: string }>).push({ type: 'text', text: 'pushed block' });
    store.ingestLegacyProps({ messages: [mutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.blocks).toHaveLength(2);

    // 6. In-place reaction emoji mutation must bust cache.
    safeParseSpy.mockClear();
    (mutable.reaction as { emoji: string; author: string }).emoji = '🔥';
    store.ingestLegacyProps({ messages: [mutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.reaction?.emoji).toBe('🔥');

    // 7. In-place nested mutations: middle block text, image url, button disabled, action disabled.
    const nestedMutable: Record<string, unknown> = {
      ...makeTextMessage('nested-1', 'first'),
      blocks: [
        { type: 'text', text: 'first' },
        { type: 'text', text: 'middle-before' },
        { type: 'image', url: 'https://example.com/a.png' },
        { type: 'buttons', buttons: [{ id: 'btn-1', label: 'Go', action: 'go', disabled: false }] },
      ],
      actions: [{ id: 'act-1', label: 'Retry', action: 'retry', disabled: false }],
    };
    safeParseSpy.mockClear();
    store.ingestLegacyProps({ messages: [nestedMutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);

    safeParseSpy.mockClear();
    store.ingestLegacyProps({ messages: [nestedMutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(0);

    // Mutate middle block text in place
    (nestedMutable.blocks as Array<Record<string, unknown>>)[1].text = 'middle-after';
    store.ingestLegacyProps({ messages: [nestedMutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.blocks[1]).toEqual({ type: 'text', text: 'middle-after' });

    // Mutate image url in place
    safeParseSpy.mockClear();
    (nestedMutable.blocks as Array<Record<string, unknown>>)[2].url = 'https://example.com/b.png';
    store.ingestLegacyProps({ messages: [nestedMutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.blocks[2]).toEqual({ type: 'image', url: 'https://example.com/b.png' });

    // Mutate button disabled flag in place
    safeParseSpy.mockClear();
    ((nestedMutable.blocks as Array<Record<string, unknown>>)[3].buttons as Array<Record<string, unknown>>)[0].disabled = true;
    store.ingestLegacyProps({ messages: [nestedMutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect((store.getSnapshot().messages[0]?.blocks[3] as { readonly buttons: readonly { readonly disabled?: boolean }[] }).buttons[0]?.disabled).toBe(true);

    // Mutate action disabled flag in place
    safeParseSpy.mockClear();
    (nestedMutable.actions as Array<Record<string, unknown>>)[0].disabled = true;
    store.ingestLegacyProps({ messages: [nestedMutable] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.actions?.[0]?.disabled).toBe(true);

    // 8. In-place defensive text/timestamp/reactions mutations must bust cache.
    for (const mutate of [
      () => { mutable.text = 'legacy-text-b'; },
      () => { mutable.timestamp = 2000; },
      () => { mutable.reactions = ['b']; },
    ]) {
      store.ingestLegacyProps({ messages: [mutable] });
      safeParseSpy.mockClear();
      mutate();
      store.ingestLegacyProps({ messages: [mutable] });
      expect(safeParseSpy).toHaveBeenCalledTimes(1);
    }
  });

  it('rejects invalid non-message props without mutating store or leaving half-mounted roots', () => {
    const store = createChatStore();
    store.ingestLegacyProps({ chatSurfaceMode: 'full', messages: [makeTextMessage('ok-1', 'valid')] });
    const prevSeq = store.getErrorResetSeq();

    expect(() => store.ingestLegacyProps({ composerHidden: 'yes' })).toThrow();
    expect(() => store.ingestLegacyProps({ messages: 'not-an-array' })).toThrow();
    expect(() => store.patchSurface({ chatSurfaceMode: 'bogus' as never })).toThrow();
    expect(() => store.patchComposer({ composerDisabled: 'nope' as never })).toThrow();
    expect(() => store.patchExtensions({ avatarToolRequests: null as never })).toThrow();
    expect(() => store.patchExtensions({ avatarToolRequests: 'bad' as never })).toThrow();
    expect(store.getSnapshot().messages).toHaveLength(1);
    expect(store.getErrorResetSeq()).toBe(prevSeq);

    const container = makeContainer();
    expect(() => {
      mount(container, { composerHidden: 'yes' } as unknown as ChatWindowProps);
    }).toThrow();
    expect(container.textContent).toBe('');

    act(() => {
      mount(container, { chatSurfaceMode: 'full', messages: [makeTextMessage('ok-2', 'mounted cleanly')] } as ChatWindowProps);
    });
    expect(container.textContent).toContain('mounted cleanly');

    expect(() => {
      mount(container, { composerHidden: 'yes' } as unknown as ChatWindowProps);
    }).toThrow();
    expect(container.textContent).toContain('mounted cleanly');
  });

  it('keeps turnId optional and never fabricates turnId for direct yui-guide-* messages', () => {
    const store = createChatStore();
    const normal = store.appendMessage(makeTextMessage('a-1', 'hello', { turnId: 'turn-99' }));
    expect(normal?.turnId).toBe('turn-99');

    const guide = store.appendMessage(makeTextMessage('yui-guide-step-1', 'follow me'));
    expect(guide).not.toBeNull();
    expect(guide?.id).toBe('yui-guide-step-1');
    expect(guide?.turnId).toBeUndefined();

    // Patching a message preserves its existing turnId and repairs malformed blocks.
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const patched = store.patchMessage('a-1', {
      blocks: [{ type: 'text', text: 'updated' }, { type: 'image', url: '' }],
    });
    expect(patched?.turnId).toBe('turn-99');
    expect(patched?.blocks).toEqual([{ type: 'text', text: 'updated' }]);

    // No-op patchMessage must return the existing object without committing or bumping errorResetSeq.
    const beforeNoOpPatchSeq = store.getErrorResetSeq();
    const beforeNoOpPatchMessages = store.getSnapshot().messages;
    const noOpListener = vi.fn();
    store.subscribeSlice(s => s.messages, noOpListener);
    const sameRef = store.patchMessage('a-1', {});
    expect(sameRef).toBe(patched);
    expect(store.getSnapshot().messages).toBe(beforeNoOpPatchMessages);
    expect(store.getErrorResetSeq()).toBe(beforeNoOpPatchSeq);
    expect(noOpListener).not.toHaveBeenCalled();

    store.removeMessages(['yui-guide-step-1']);
    expect(store.getSnapshot().messages.map(m => m.id)).toEqual(['a-1']);

    // Standalone validateAndRepairMessage preserves turnId on repair and keeps undefined when omitted.
    const repairedGuide = validateAndRepairMessage({
      ...makeTextMessage('yui-guide-2', 'guide ok'),
      blocks: [{ type: 'text', text: 'guide ok' }, { type: 'link' }],
    });
    expect(repairedGuide?.turnId).toBeUndefined();
    expect(repairedGuide?.blocks).toEqual([{ type: 'text', text: 'guide ok' }]);
  });

  it('bypasses cache on non-enumerable own fields and never invokes message getters during snapshot capture or match', () => {
    const store = createChatStore();
    const safeParseSpy = vi.spyOn(chatMessageSchema, 'safeParse');

    // 1. Non-enumerable own `id` mutated in place must not hit stale cache.
    const nonEnumMsg: Record<string, unknown> = {
      role: 'assistant',
      author: 'Neko',
      time: '12:00',
      blocks: [{ type: 'text', text: 'non-enum' }],
    };
    Object.defineProperty(nonEnumMsg, 'id', {
      value: 'old',
      writable: true,
      enumerable: false,
      configurable: true,
    });
    store.ingestLegacyProps({ messages: [nonEnumMsg] });
    expect(store.getSnapshot().messages[0]?.id).toBe('old');

    safeParseSpy.mockClear();
    nonEnumMsg.id = 'new';
    store.ingestLegacyProps({ messages: [nonEnumMsg] });
    expect(safeParseSpy).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().messages[0]?.id).toBe('new');

    // 2. Message with a throwing undeclared getter must not throw on initial mount or update
    // (Zod ignores undeclared fields, so snapshot capture must inspect descriptors first).
    let getterCalls = 0;
    const msgWithGetter: Record<string, unknown> = {
      ...makeTextMessage('getter-1', 'valid with getter'),
    };
    Object.defineProperty(msgWithGetter, 'undeclaredBoom', {
      enumerable: true,
      configurable: true,
      get() {
        getterCalls += 1;
        throw new Error('getter must not be invoked');
      },
    });
    const container = makeContainer();
    expect(() => {
      act(() => {
        mount(container, {
          chatSurfaceMode: 'full',
          messages: [msgWithGetter],
        } as unknown as ChatWindowProps);
      });
    }).not.toThrow();
    expect(getterCalls).toBe(0);
    expect(container.textContent).toContain('valid with getter');

    // 3. Converting an already-cached plain property into a throwing getter on a later ingest
    // must miss cache without invoking the getter.
    const plainThenGetter: Record<string, unknown> = {
      ...makeTextMessage('getter-2', 'initially plain'),
      extraNote: 'plain',
    };
    store.ingestLegacyProps({ messages: [plainThenGetter] });
    expect(store.getSnapshot().messages[0]?.id).toBe('getter-2');

    let lateGetterCalls = 0;
    Object.defineProperty(plainThenGetter, 'extraNote', {
      enumerable: true,
      configurable: true,
      get() {
        lateGetterCalls += 1;
        throw new Error('late getter must not be invoked');
      },
    });
    expect(() => {
      store.ingestLegacyProps({ messages: [plainThenGetter] });
    }).not.toThrow();
    expect(lateGetterCalls).toBe(0);
    expect(store.getSnapshot().messages[0]?.id).toBe('getter-2');
  });

  it('freezes validated messages and snapshots without freezing caller raw inputs, and treats deep uiNotice empty patches as no-ops', () => {
    const store = createChatStore();
    const raw: Record<string, unknown> = {
      ...makeTextMessage('imm-1', 'immutable check', { status: 'sent' }),
      blocks: [
        { type: 'text', text: 'immutable check' },
        {
          type: 'nekopower_ask',
          taskId: 'task-1',
          questionId: 'q-1',
          title: 'Confirm',
          question: { prompt: 'Proceed?', meta: { step: 1 } },
          state: 'pending',
        },
      ],
    };

    const appended = store.appendMessage(raw);
    expect(appended).not.toBeNull();
    expect(Object.isFrozen(appended)).toBe(true);
    expect(Object.isFrozen(appended!.blocks)).toBe(true);
    expect(Object.isFrozen(appended!.blocks[0])).toBe(true);
    expect(Object.isFrozen(store.getSnapshot())).toBe(true);
    expect(Object.isFrozen(store.getSnapshot().messages)).toBe(true);

    // Caller attempting to mutate returned message throws in strict mode and cannot corrupt cache/snapshot.
    expect(() => {
      (appended as unknown as { status: string }).status = 'failed';
    }).toThrow(TypeError);
    // Even sloppy-mode assignment must leave cached & snapshot state untouched.
    const sloppyMutate = new Function('m', 'm.status = "failed";');
    sloppyMutate(appended);
    store.replaceMessages([raw]);
    expect(store.getSnapshot().messages[0]?.status).toBe('sent');

    // Caller's own raw input (including nested unknown payload) must stay mutable and unfrozen.
    expect(Object.isFrozen(raw)).toBe(false);
    const rawAsk = (raw.blocks as Array<Record<string, unknown>>)[1];
    const rawMeta = (rawAsk.question as { meta: { step: number } }).meta;
    expect(Object.isFrozen(rawMeta)).toBe(false);
    rawMeta.step = 2;
    store.replaceMessages([raw]);
    const updatedAskBlock = store.getSnapshot().messages[0]?.blocks[1];
    expect(updatedAskBlock?.type).toBe('nekopower_ask');
    if (updatedAskBlock?.type === 'nekopower_ask') {
      expect((updatedAskBlock.question.meta as { readonly step: number }).step).toBe(2);
    }

    // Empty patchMessage(id, {}) on a >8-level nested task_outcome.uiNotice.parts message must be a strict no-op.
    let deepNotice: Record<string, unknown> = { fallback: 'leaf' };
    for (let depth = 0; depth < 12; depth += 1) {
      deepNotice = { fallback: `lvl-${depth}`, parts: [deepNotice] };
    }
    const deepMsg = store.appendMessage({
      ...makeTextMessage('deep-notice-1', 'outcome'),
      blocks: [
        {
          type: 'task_outcome',
          commissionId: 'comm-1',
          status: 'completed',
          title: 'Done',
          uiNotice: deepNotice,
          detailRef: { page: 'commission', commission: 'comm-1' },
        },
      ],
    });
    expect(deepMsg).not.toBeNull();
    const seqBefore = store.getErrorResetSeq();
    const listBefore = store.getSnapshot().messages;
    const listener = vi.fn();
    store.subscribeSlice(s => s.messages, listener);

    const patchedSame = store.patchMessage('deep-notice-1', {});
    expect(patchedSame).toBe(deepMsg);
    expect(store.getSnapshot().messages).toBe(listBefore);
    expect(store.getErrorResetSeq()).toBe(seqBefore);
    expect(listener).not.toHaveBeenCalled();
  });
});

describe('ChatStore ErrorBoundary unconditional recovery, slice isolation, and unmount cleanup', () => {
  it('unconditionally increments errorResetSeq on ingestLegacyProps to recover from transient non-data errors', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const store = createChatStore({ chatSurfaceMode: 'full', messages: [makeTextMessage('m1', 'hi')] });

    let shouldThrow = true;
    function TransientChild({ activeStore }: { activeStore: ChatStore }) {
      const count = useChatStoreSelector(activeStore, s => s.messages.length);
      if (shouldThrow) {
        throw new Error('transient error with private chat body');
      }
      return React.createElement('p', null, `recovered:${count}`);
    }

    const container = makeContainer();
    const root = ReactDOM.createRoot(container);

    act(() => {
      root.render(
        React.createElement(
          StoreErrorBoundaryHost,
          { store },
          React.createElement(TransientChild, { activeStore: store }),
        ),
      );
    });
    expect(container.textContent).toBe('');
    expect(warn).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(warn.mock.calls)).not.toContain('private chat body');

    // Now the transient fault is gone, and the host re-calls ingestLegacyProps
    // with shallow-equal props (identical messages & identical slices).
    shouldThrow = false;
    const seqBefore = store.getErrorResetSeq();
    const snapshotBefore = store.getSnapshot();
    act(() => {
      store.ingestLegacyProps({ chatSurfaceMode: 'full', messages: [snapshotBefore.messages[0]] });
    });

    expect(store.getErrorResetSeq()).toBe(seqBefore + 1);
    expect(store.getSnapshot()).toBe(snapshotBefore);
    expect(container.textContent).toBe('recovered:1');

    // Data-driven recovery via store.replaceMessages([]) also recovers without root.render().
    shouldThrow = true;
    act(() => {
      store.appendMessage(makeTextMessage('m2', 'trigger again'));
    });
    expect(container.textContent).toBe('');

    shouldThrow = false;
    act(() => {
      store.replaceMessages([]);
    });
    expect(container.textContent).toBe('recovered:0');

    // No-op direct mutations must not bump errorResetSeq unnecessarily, while
    // ingestLegacyProps always bumps it unconditionally.
    const seqAfterRecovery = store.getErrorResetSeq();
    store.removeMessages(['does-not-exist']);
    store.setCaption(null);
    store.replaceMessages([]);
    expect(store.getErrorResetSeq()).toBe(seqAfterRecovery);

    // Replacing a failed store with a fresh healthy store that has the exact same
    // errorResetSeq === 1 must immediately reset ChatErrorBoundary and render.
    const failedStore = createChatStore({ chatSurfaceMode: 'full', messages: [makeTextMessage('bad', 'boom')] });
    const replacementStore = createChatStore({ chatSurfaceMode: 'full', messages: [makeTextMessage('good', 'healthy')] });
    expect(failedStore.getErrorResetSeq()).toBe(1);
    expect(replacementStore.getErrorResetSeq()).toBe(1);

    function StoreAwareChild({ activeStore }: { activeStore: ChatStore }) {
      const firstId = useChatStoreSelector(activeStore, s => s.messages[0]?.id ?? '');
      if (firstId === 'bad') {
        throw new Error('storeA render crash');
      }
      return React.createElement('p', null, `healthy:${firstId}`);
    }

    const swapContainer = makeContainer();
    const swapRoot = ReactDOM.createRoot(swapContainer);
    act(() => {
      swapRoot.render(
        React.createElement(
          StoreErrorBoundaryHost,
          { store: failedStore },
          React.createElement(StoreAwareChild, { activeStore: failedStore }),
        ),
      );
    });
    expect(swapContainer.textContent).toBe('');

    act(() => {
      swapRoot.render(
        React.createElement(
          StoreErrorBoundaryHost,
          { store: replacementStore },
          React.createElement(StoreAwareChild, { activeStore: replacementStore }),
        ),
      );
    });
    expect(swapContainer.textContent).toBe('healthy:good');
    act(() => swapRoot.unmount());

    act(() => root.unmount());
  });

  it('does not re-invoke root.render() on repeated mount() calls and distinguishes owned vs external store unmount cleanup', () => {
    const originalCreateRoot = ReactDOM.createRoot;
    let renderCalls = 0;
    vi.spyOn(ReactDOM, 'createRoot').mockImplementation((...args) => {
      const realRoot = originalCreateRoot(...args);
      const originalRender = realRoot.render.bind(realRoot);
      realRoot.render = ((children: React.ReactNode) => {
        renderCalls += 1;
        return originalRender(children);
      }) as typeof realRoot.render;
      return realRoot;
    });

    const createdOwnedStores: ChatStore[] = [];
    const originalCreateChatStore = chatStoreModule.createChatStore;
    vi.spyOn(chatStoreModule, 'createChatStore').mockImplementation((...args) => {
      const created = originalCreateChatStore(...args);
      createdOwnedStores.push(created);
      return created;
    });

    // 1. Owned store path via legacy mount(): root.render called once, unmount() disposes internal store.
    const container = makeContainer();
    act(() => {
      mount(container, { chatSurfaceMode: 'full', messages: [makeTextMessage('m1', 'first line')] } as ChatWindowProps);
    });
    expect(renderCalls).toBe(1);
    expect(container.textContent).toContain('first line');
    expect(createdOwnedStores).toHaveLength(1);
    const ownedStore = createdOwnedStores[0];
    expect(ownedStore.getSubscriberCount()).toBeGreaterThan(0);
    // Register a manual listener on the owned store to distinguish store.dispose()
    // from React's own component unmount cleanup.
    const ownedManualListener = vi.fn();
    ownedStore.subscribeSlice(s => s.messages, ownedManualListener);

    act(() => {
      mount(container, { chatSurfaceMode: 'full', messages: [makeTextMessage('m1', 'first line'), makeTextMessage('m2', 'second line')] } as ChatWindowProps);
    });
    expect(renderCalls).toBe(1);
    expect(container.textContent).toContain('second line');
    expect(ownedManualListener).toHaveBeenCalledTimes(1);

    act(() => {
      unmount(container);
    });
    expect(ownedStore.getSubscriberCount()).toBe(0);
    ownedStore.appendMessage(makeTextMessage('after-owned-unmount', 'ignored'));
    expect(ownedManualListener).toHaveBeenCalledTimes(1);

    // 2. External store path via mountWithStore(): unmounting one container clears only that
    // container's React subscribers and must NOT dispose external listeners or a second container.
    const externalStore = originalCreateChatStore({ chatSurfaceMode: 'full', messages: [] });
    const containerA = makeContainer();
    const containerB = makeContainer();
    const manualListener = vi.fn();
    externalStore.subscribeSlice(s => s.messages, manualListener);
    expect(externalStore.getSubscriberCount()).toBe(1);

    act(() => {
      mountWithStore(containerA, externalStore);
    });
    const subsWithOneContainer = externalStore.getSubscriberCount();
    expect(subsWithOneContainer).toBeGreaterThan(1);

    act(() => {
      mountWithStore(containerB, externalStore);
    });
    const subsWithTwoContainers = externalStore.getSubscriberCount();
    expect(subsWithTwoContainers).toBeGreaterThan(subsWithOneContainer);

    act(() => {
      unmount(containerA);
    });
    expect(externalStore.getSubscriberCount()).toBe(subsWithOneContainer);

    act(() => {
      externalStore.appendMessage(makeTextMessage('still-alive', 'shared update'));
    });
    expect(manualListener).toHaveBeenCalledTimes(1);
    expect(containerB.textContent).toContain('shared update');

    act(() => {
      unmount(containerB);
    });
    expect(externalStore.getSubscriberCount()).toBe(1);

    externalStore.appendMessage(makeTextMessage('still-subscribed', 'manual only'));
    expect(manualListener).toHaveBeenCalledTimes(2);

    // Explicit dispose() clears remaining external subscribers.
    externalStore.dispose();
    expect(externalStore.getSubscriberCount()).toBe(0);
    externalStore.appendMessage(makeTextMessage('after-dispose', 'ignored'));
    expect(manualListener).toHaveBeenCalledTimes(2);

    // 3. Replacing a container's store via mountWithStore() remounts the subtree so
    // draft text typed against storeA cannot leak into storeB's submit handler.
    const submitA = vi.fn();
    const submitB = vi.fn();
    const storeA = originalCreateChatStore({
      chatSurfaceMode: 'full',
      messages: [makeTextMessage('a1', 'session A')],
      onComposerSubmit: submitA,
    });
    const storeB = originalCreateChatStore({
      chatSurfaceMode: 'full',
      messages: [makeTextMessage('b1', 'session B')],
      onComposerSubmit: submitB,
    });
    const swapDraftContainer = makeContainer();
    act(() => {
      mountWithStore(swapDraftContainer, storeA);
    });
    const draftBoxA = swapDraftContainer.querySelector('textarea') as HTMLTextAreaElement | null;
    expect(draftBoxA).not.toBeNull();
    act(() => {
      fireEvent.change(draftBoxA!, { target: { value: 'draft for store A' } });
    });
    expect(draftBoxA!.value).toBe('draft for store A');

    act(() => {
      mountWithStore(swapDraftContainer, storeB);
    });
    const draftBoxB = swapDraftContainer.querySelector('textarea') as HTMLTextAreaElement | null;
    expect(draftBoxB).not.toBeNull();
    expect(draftBoxB!.value).toBe('');
    expect(swapDraftContainer.textContent).toContain('session B');
  });

  it('isolates subscriber selector/listener/errorReset exceptions without aborting commits or skipping other subscribers', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const store = createChatStore();

    const healthyListener = vi.fn();
    const healthyResetListener = vi.fn();

    let shouldSelectorThrow = false;
    store.subscribeSlice(
      (s) => {
        if (shouldSelectorThrow) throw new Error('bad selector with private secret');
        return s.messages.length;
      },
      vi.fn(),
    );
    store.subscribeSlice(
      s => s.messages,
      () => { throw new TypeError('bad listener with private secret'); },
    );
    store.subscribeSlice(s => s.messages, healthyListener);

    store.subscribeErrorReset(() => { throw new RangeError('bad reset with private secret'); });
    store.subscribeErrorReset(healthyResetListener);
    shouldSelectorThrow = true;

    // Must not throw back to the writer and must still deliver to healthy subscribers.
    let appended = null;
    expect(() => {
      appended = store.appendMessage(makeTextMessage('m1', 'hello'));
    }).not.toThrow();

    expect(appended).not.toBeNull();
    expect(store.getSnapshot().messages).toHaveLength(1);
    expect(healthyListener).toHaveBeenCalledTimes(1);
    expect(healthyResetListener).toHaveBeenCalledTimes(1);
    // Warnings must only record sanitized stage/category, never private error messages.
    expect(warn).toHaveBeenCalledTimes(3);
    expect(JSON.stringify(warn.mock.calls)).not.toContain('private secret');

    // Diagnostic resilience: thrown Error with a throwing `name` getter AND a throwing `console.warn`
    // must never abort dispatch to remaining slice subscribers or errorResetListeners.
    const throwingNameError = new Error('hidden private text');
    let nameGetterCalls = 0;
    Object.defineProperty(throwingNameError, 'name', {
      configurable: true,
      get() {
        nameGetterCalls += 1;
        throw new Error('name getter boom');
      },
    });
    warn.mockImplementation(() => {
      throw new Error('console.warn boom');
    });

    const resilientStore = createChatStore();
    const order: string[] = [];
    let shouldBadSelThrow = false;
    resilientStore.subscribeSlice(
      (s) => {
        if (shouldBadSelThrow) throw throwingNameError;
        return s.messages.length;
      },
      vi.fn(),
    );
    resilientStore.subscribeSlice(
      s => s.messages,
      () => { throw throwingNameError; },
    );
    let unsubVictim: (() => void) | null = null;
    resilientStore.subscribeSlice(s => s.messages, () => {
      order.push('A');
      unsubVictim?.();
    });
    unsubVictim = resilientStore.subscribeSlice(s => s.messages, () => {
      order.push('B-unsubscribed');
    });
    resilientStore.subscribeSlice(s => s.messages, () => {
      order.push('C');
    });
    resilientStore.subscribeErrorReset(() => { throw throwingNameError; });
    resilientStore.subscribeErrorReset(() => {
      order.push('reset-healthy');
    });

    shouldBadSelThrow = true;
    expect(() => {
      resilientStore.appendMessage(makeTextMessage('m-resilient', 'ok'));
    }).not.toThrow();

    expect(nameGetterCalls).toBe(0);
    // Listener B was unsubscribed by Listener A during the same dispatch batch and must be skipped.
    expect(order).toEqual(['A', 'C', 'reset-healthy']);
  });

  it('keeps useChatStoreSelector synchronized when selector props or store identity change', () => {
    const storeA = createChatStore({
      chatSurfaceMode: 'full',
      messages: [makeTextMessage('m1', 'first')],
    });
    const storeB = createChatStore({
      chatSurfaceMode: 'full',
      messages: [makeTextMessage('m2', 'from store B')],
    });

    let renders = 0;
    function TargetWatcher({ activeStore, targetId }: { activeStore: ChatStore; targetId: string }) {
      renders += 1;
      const present = useChatStoreSelector(
        activeStore,
        s => s.messages.some(m => m.id === targetId),
      );
      return React.createElement('span', null, `${targetId}:${present ? 'yes' : 'no'}`);
    }

    const container = makeContainer();
    const root = ReactDOM.createRoot(container);

    // Step 1: initial targetId='m1' exists -> renders true (entry.lastValue starts as true).
    act(() => {
      root.render(React.createElement(TargetWatcher, { activeStore: storeA, targetId: 'm1' }));
    });
    expect(container.textContent).toBe('m1:yes');

    // Step 2: prop changes to targetId='m2' (not yet in storeA) -> renders false.
    act(() => {
      root.render(React.createElement(TargetWatcher, { activeStore: storeA, targetId: 'm2' }));
    });
    expect(container.textContent).toBe('m2:no');
    const rendersBeforeAppend = renders;

    // Step 3: directly appending 'm2' (with no intermediate store event) flips
    // selector result from false -> true and MUST re-render even though
    // entry.lastValue from Step 1 was true.
    act(() => {
      storeA.appendMessage(makeTextMessage('m2', 'arrived'));
    });
    expect(container.textContent).toBe('m2:yes');
    expect(renders).toBe(rendersBeforeAppend + 1);

    // Unrelated message after settling must not wake TargetWatcher.
    const rendersAfterArrive = renders;
    act(() => {
      storeA.appendMessage(makeTextMessage('m-other', 'unrelated'));
    });
    expect(renders).toBe(rendersAfterArrive);
    expect(container.textContent).toBe('m2:yes');

    // Step 4: switching store prop from storeA -> storeB resets caches and tracks storeB updates.
    act(() => {
      root.render(React.createElement(TargetWatcher, { activeStore: storeB, targetId: 'm3' }));
    });
    expect(container.textContent).toBe('m3:no');

    act(() => {
      storeB.appendMessage(makeTextMessage('m3', 'arrived in B'));
    });
    expect(container.textContent).toBe('m3:yes');

    act(() => root.unmount());
  });

  it('does not let a suspended concurrent transition selector hijack the active committed subscription', () => {
    const store = createChatStore({
      title: 'Shared',
      assistantName: 'Shared',
    });

    const suspendRef: { resolve: (() => void) | null } = { resolve: null };
    const pendingPromise = new Promise<void>((resolve) => {
      suspendRef.resolve = resolve;
    });
    let suspended = false;
    let suspendAttempts = 0;

    function MaybeSuspend({ shouldSuspend }: { shouldSuspend: boolean }) {
      if (shouldSuspend && !suspended) {
        suspendAttempts += 1;
        throw pendingPromise;
      }
      return null;
    }

    const triggerRef: { start: (() => void) | null } = { start: null };
    function TransitionHarness() {
      const [mode, setMode] = React.useState<'title' | 'assistant'>('title');
      triggerRef.start = () => {
        React.startTransition(() => {
          setMode('assistant');
        });
      };
      const label = useChatStoreSelector(
        store,
        mode === 'title' ? (s => s.chrome.title ?? '') : (s => s.chrome.assistantName ?? ''),
      );
      return React.createElement(
        React.Suspense,
        { fallback: React.createElement('span', null, 'loading') },
        React.createElement('span', null, `${mode}:${label}`),
        React.createElement(MaybeSuspend, { shouldSuspend: mode === 'assistant' }),
      );
    }

    const container = makeContainer();
    const root = ReactDOM.createRoot(container);
    act(() => {
      root.render(React.createElement(TransitionHarness));
    });
    expect(container.textContent).toBe('title:Shared');

    // Start a transition to the assistantName selector that suspends before commit.
    act(() => {
      triggerRef.start?.();
    });
    expect(suspendAttempts).toBeGreaterThan(0);
    expect(container.textContent).toBe('title:Shared');

    // While the transition is suspended, updating the still-committed title slice
    // MUST immediately update the visible UI.
    act(() => {
      store.patchChrome({ title: 'Updated Title' });
    });
    expect(container.textContent).toBe('title:Updated Title');

    act(() => {
      suspended = true;
      suspendRef.resolve?.();
      root.unmount();
    });
  });

  it('isolates slice subscriptions so message and caption churn do not wake unrelated slice subscribers', () => {
    const store = createChatStore();
    const onSubmit = vi.fn();
    const initialProps = {
      chatSurfaceMode: 'compact',
      title: 'Neko Chat',
      composerDisabled: false,
      galgameOptions: [],
      theaterPresentation: { active: false, phase: 'inactive' },
      onComposerSubmit: onSubmit,
      messages: [makeTextMessage('m1', 'hello')],
    };
    store.ingestLegacyProps(initialProps);

    const chromeListener = vi.fn();
    const surfaceListener = vi.fn();
    const composerListener = vi.fn();
    const extensionsListener = vi.fn();
    const handlersListener = vi.fn();
    const messagesListener = vi.fn();

    store.subscribeSlice(s => s.chrome, chromeListener);
    store.subscribeSlice(s => s.surface, surfaceListener);
    store.subscribeSlice(s => s.composer, composerListener);
    store.subscribeSlice(s => s.extensions, extensionsListener);
    store.subscribeSlice(s => s.handlers, handlersListener);
    store.subscribeSlice(s => s.messages, messagesListener);

    // Stream updates + caption updates + re-ingesting equivalent object literals
    // must keep unrelated slices referentially stable and wake 0 unrelated listeners.
    store.setCaption({ turnId: 't1', segmentId: 's1', text: 'hi', isEnded: false });
    store.appendMessage(makeTextMessage('m2', 'world'));
    store.ingestLegacyProps({
      ...initialProps,
      galgameOptions: [],
      theaterPresentation: { active: false, phase: 'inactive' },
      messages: [...store.getSnapshot().messages, makeTextMessage('m3', 'stream chunk')],
    });

    expect(messagesListener).toHaveBeenCalledTimes(2);
    expect(chromeListener).toHaveBeenCalledTimes(0);
    expect(surfaceListener).toHaveBeenCalledTimes(0);
    expect(composerListener).toHaveBeenCalledTimes(0);
    expect(extensionsListener).toHaveBeenCalledTimes(0);
    expect(handlersListener).toHaveBeenCalledTimes(0);

    // Verify StoreErrorBoundaryHost children bailout: unrelated React subscriber
    // renders 0 extra times when messages/errorResetSeq advance.
    let chromeRenderCount = 0;
    function ChromeConsumer({ activeStore }: { activeStore: ChatStore }) {
      chromeRenderCount += 1;
      const title = useChatStoreSelector(activeStore, s => s.chrome.title);
      return React.createElement('span', null, title ?? '');
    }

    const container = makeContainer();
    const root = ReactDOM.createRoot(container);
    act(() => {
      root.render(
        React.createElement(
          StoreErrorBoundaryHost,
          { store },
          React.createElement(ChromeConsumer, { activeStore: store }),
        ),
      );
    });
    expect(chromeRenderCount).toBe(1);

    act(() => {
      store.appendMessage(makeTextMessage('m4', 'more text'));
      store.setCaption({ turnId: 't1', segmentId: 's2', text: 'more', isEnded: true });
    });
    expect(chromeRenderCount).toBe(1);

    act(() => {
      store.patchChrome({ title: 'Updated Title' });
    });
    expect(chromeRenderCount).toBe(2);
    expect(container.textContent).toBe('Updated Title');

    act(() => root.unmount());
  });

  it('strictly isolates FullChatSurface and CompactChatApp as two separate React subtrees (red line #1)', () => {
    const store = createChatStore({
      chatSurfaceMode: 'full',
      messages: [makeTextMessage('m1', 'hello surface')],
    });
    const container = makeContainer();

    act(() => {
      mountWithStore(container, store);
    });

    // Full mode mounts FullChatSurface (no data-compact-chat-state) and never mounts CompactChatApp.
    const fullMain = container.querySelector('main.app-shell');
    expect(fullMain).not.toBeNull();
    expect(fullMain?.getAttribute('data-chat-surface-mode')).toBe('full');
    expect(fullMain?.hasAttribute('data-compact-chat-state')).toBe(false);

    const fullTextarea = container.querySelector('textarea') as HTMLTextAreaElement | null;
    expect(fullTextarea).not.toBeNull();
    act(() => {
      fireEvent.change(fullTextarea!, { target: { value: 'full-only draft' } });
    });
    expect(fullTextarea!.value).toBe('full-only draft');

    // Switching to compact unmounts FullChatSurface completely and mounts CompactChatApp
    // as a distinct <main> DOM subtree with fresh local state.
    act(() => {
      store.patchSurface({ chatSurfaceMode: 'compact', compactChatState: 'input' });
    });
    const compactMain = container.querySelector('main.app-shell');
    expect(compactMain).not.toBeNull();
    expect(compactMain).not.toBe(fullMain);
    expect(compactMain?.getAttribute('data-chat-surface-mode')).toBe('compact');
    expect(compactMain?.hasAttribute('data-compact-chat-state')).toBe(true);

    const compactTextarea = container.querySelector('textarea') as HTMLTextAreaElement | null;
    expect(compactTextarea).not.toBeNull();
    expect(compactTextarea!.value).toBe('');

    // Switching back to full mounts a brand-new FullChatSurface subtree with fresh local state.
    act(() => {
      store.patchSurface({ chatSurfaceMode: 'full' });
    });
    const remountedFullMain = container.querySelector('main.app-shell');
    expect(remountedFullMain).not.toBeNull();
    expect(remountedFullMain).not.toBe(fullMain);
    expect(remountedFullMain).not.toBe(compactMain);
    expect(remountedFullMain?.getAttribute('data-chat-surface-mode')).toBe('full');
    expect(remountedFullMain?.hasAttribute('data-compact-chat-state')).toBe(false);
    const remountedFullTextarea = container.querySelector('textarea') as HTMLTextAreaElement | null;
    expect(remountedFullTextarea?.value).toBe('');
  });

  it('replaces segment text even when segment text equals previous cumulative text, and reserves settlement for settlementOnly/segments', () => {
    const store = createChatStore();

    store.setCaption({ turnId: 't-dup', segmentId: 's1', text: 'Hello', isEnded: false });
    store.setCaption({ turnId: 't-dup', segmentId: 's2', text: 'Hello', isEnded: false });
    expect(store.getSnapshot().caption?.text).toBe('Hello Hello');

    // Updating s2 to 'Hello Hello' (matching old cumulative text) must still replace s2 -> 'Hello Hello Hello'
    store.setCaption({ turnId: 't-dup', segmentId: 's2', text: 'Hello Hello', isEnded: false });
    expect(store.getSnapshot().caption?.text).toBe('Hello Hello Hello');
    expect(store.getSnapshot().caption?.segments).toEqual([
      { segmentId: 's1', text: 'Hello' },
      { segmentId: 's2', text: 'Hello Hello' },
    ]);

    // Explicit settlementOnly updates end flags without altering segment breakdown
    store.setCaption({ turnId: 't-dup', isEnded: true, isTurnEnded: true, settlementOnly: true });
    expect(store.getSnapshot().caption?.text).toBe('Hello Hello Hello');
    expect(store.getSnapshot().caption?.isEnded).toBe(true);
    expect(store.getSnapshot().caption?.isTurnEnded).toBe(true);
    expect(store.getSnapshot().caption?.segments).toEqual([
      { segmentId: 's1', text: 'Hello' },
      { segmentId: 's2', text: 'Hello Hello' },
    ]);

    // Turn lifecycle slice normalizes, deduplicates, and clears independently
    store.setTurnLifecycle({ turnId: 't-dup', acceptStreaming: true, turnEnded: false });
    const firstLifecycle = store.getSnapshot().turnLifecycle;
    expect(firstLifecycle).toEqual({ turnId: 't-dup', acceptStreaming: true, turnEnded: false });
    store.setTurnLifecycle({ turnId: 't-dup', acceptStreaming: true, turnEnded: false });
    expect(store.getSnapshot().turnLifecycle).toBe(firstLifecycle);
    store.setTurnLifecycle(null);
    expect(store.getSnapshot().turnLifecycle).toBeNull();
    store.dispose();
  });
});
