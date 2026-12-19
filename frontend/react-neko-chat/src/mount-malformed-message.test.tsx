import { act } from '@testing-library/react';
import ReactDOM from 'react-dom/client';
import type { ChatWindowProps } from './App';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ChatErrorBoundary from './ui/ChatErrorBoundary';
import { dropInvalidChatMessageParts, parseChatWindowProps } from './message-schema';
import { mount, unmount } from './mount';

const containers = new Set<HTMLElement>();

function makeContainer() {
  const container = document.createElement('div');
  document.body.appendChild(container);
  containers.add(container);
  return container;
}

function textMessage(id: string, text: string) {
  return { id, role: 'assistant', author: 'Neko', time: '10:00', blocks: [{ type: 'text', text }] };
}

// Host data is untyped at runtime; cast so malformed shapes reach mount().
function mountRaw(container: HTMLElement, messages: unknown[]) {
  mount(container, { chatSurfaceMode: 'full', messages } as unknown as ChatWindowProps);
}

afterEach(() => {
  for (const container of containers) {
    act(() => unmount(container));
    container.remove();
  }
  containers.clear();
  vi.restoreAllMocks();
});

describe('malformed chat messages', () => {
  it('drops only the invalid block and keeps the rest of the message', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const secret = 'private words that must not be logged';
    const mixed = {
      ...textMessage('mixed-1', 'kept text'),
      blocks: [{ type: 'text', text: 'kept text' }, { type: 'image', url: '', alt: secret }],
    };

    const props = parseChatWindowProps({ messages: [textMessage('a', 'first'), mixed] });

    expect(props.messages?.map(message => message.id)).toEqual(['a', 'mixed-1']);
    expect(props.messages?.[1].blocks).toEqual([{ type: 'text', text: 'kept text' }]);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(warn.mock.calls)).not.toContain(secret);
    expect(JSON.stringify(warn.mock.calls)).not.toContain('kept text');
  });

  it('drops a message with no valid block left and logs it once across renders', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const secret = 'another private line';
    const broken = () => ({ ...textMessage('broken-1', secret), blocks: [{ type: 'text', text: 42, note: secret }] });

    const first = dropInvalidChatMessageParts([broken(), textMessage('b', 'second')]);
    const again = dropInvalidChatMessageParts([broken(), textMessage('b', 'second')]);

    expect(first.map(message => (message as { id: string }).id)).toEqual(['b']);
    expect(again.map(message => (message as { id: string }).id)).toEqual(['b']);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(warn.mock.calls)).not.toContain(secret);
  });

  it('drops invalid optional fields instead of the whole message', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const withBadOptional = { ...textMessage('opt-1', 'still shown'), createdAt: Number.NaN, sortKey: 'late' };
    const actionsOnly = {
      ...textMessage('act-1', 'unused'),
      blocks: [{ type: 'text', text: 7 }],
      actions: [{ id: 'retry', label: 'Retry', action: 'retry' }],
    };

    const kept = dropInvalidChatMessageParts([withBadOptional, actionsOnly]) as Array<Record<string, unknown>>;

    expect(kept.map(message => message.id)).toEqual(['opt-1', 'act-1']);
    expect(kept[0]).not.toHaveProperty('createdAt');
    expect(kept[0]).not.toHaveProperty('sortKey');
    expect(kept[0].blocks).toEqual([{ type: 'text', text: 'still shown' }]);
    expect(kept[1].blocks).toEqual([]);
    expect(warn).toHaveBeenCalledTimes(2);
  });

  it('keeps the valid actions, logs block totals, and never keeps a system message on actions alone', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const retry = { id: 'retry', label: 'Retry', action: 'retry' };
    const mixedActions = {
      ...textMessage('act-2', 'body'),
      blocks: [{ type: 'text', text: 'body' }, { type: 'text', text: 1 }],
      actions: [retry, { id: 'broken' }],
    };
    const systemActionsOnly = {
      ...textMessage('sys-1', 'unused'), role: 'system', blocks: [{ type: 'text', text: 2 }], actions: [retry],
    };

    const kept = dropInvalidChatMessageParts([mixedActions, systemActionsOnly]) as Array<Record<string, unknown>>;

    expect(kept.map(message => message.id)).toEqual(['act-2']);
    expect(kept[0].actions).toEqual([retry]);
    expect(warn.mock.calls[0][1]).toMatchObject({ action: 'repaired', droppedBlocks: 1, totalBlocks: 2, droppedActions: 1 });
    expect(warn.mock.calls[1][1]).toMatchObject({ action: 'dropped_message' });
  });

  it('logs a message without id once, and logs again when a different problem shows up', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const noId = () => ({ ...textMessage('', 'no id here') });
    dropInvalidChatMessageParts([noId()]);
    dropInvalidChatMessageParts([noId()]);
    expect(warn).toHaveBeenCalledTimes(1);

    const badImage = { ...textMessage('later-1', 'x'), blocks: [{ type: 'text', text: 'x' }, { type: 'image', url: '' }] };
    const badLink = { ...textMessage('later-1', 'x'), blocks: [{ type: 'text', text: 'x' }, { type: 'link' }] };
    dropInvalidChatMessageParts([badImage]);
    dropInvalidChatMessageParts([badImage]);
    dropInvalidChatMessageParts([badLink]);
    expect(warn).toHaveBeenCalledTimes(3);
    expect(JSON.stringify(warn.mock.calls)).not.toContain('no id here');
  });

  it('still rejects invalid non-message props', () => {
    expect(() => parseChatWindowProps({ composerHidden: 'yes' })).toThrow();
  });

  it('keeps rendering the other messages and later updates when one block is malformed', () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const container = makeContainer();
    const bad = { ...textMessage('bad-1', 'unused'), blocks: [{ type: 'not-a-block-type' }] };

    act(() => { mountRaw(container, [textMessage('m1', 'hello before')]); });
    expect(container.textContent).toContain('hello before');

    expect(() => act(() => {
      mountRaw(container, [textMessage('m1', 'hello before'), bad]);
    })).not.toThrow();
    expect(container.textContent).toContain('hello before');

    act(() => {
      mountRaw(container, [textMessage('m1', 'hello before'), bad, textMessage('m2', 'hello after')]);
    });
    expect(container.textContent).toContain('hello before');
    expect(container.textContent).toContain('hello after');
  });
});

describe('ChatErrorBoundary', () => {
  it('hides a render error and recovers on the next host render', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const container = makeContainer();
    const root = ReactDOM.createRoot(container);
    const Child = ({ fail }: { fail: boolean }) => {
      if (fail) throw new Error('render failed with private text');
      return <p>child ok</p>;
    };

    act(() => { root.render(<ChatErrorBoundary resetKey={1}><Child fail /></ChatErrorBoundary>); });
    expect(container.textContent).toBe('');
    expect(warn).toHaveBeenCalled();
    expect(JSON.stringify(warn.mock.calls)).not.toContain('private text');

    // The same error on every following host render warns only once.
    act(() => { root.render(<ChatErrorBoundary resetKey={2}><Child fail /></ChatErrorBoundary>); });
    act(() => { root.render(<ChatErrorBoundary resetKey={3}><Child fail /></ChatErrorBoundary>); });
    expect(warn).toHaveBeenCalledTimes(1);

    // A different error before recovery is still reported.
    const TypeFail = () => { throw new TypeError('other private text'); };
    act(() => { root.render(<ChatErrorBoundary resetKey={4}><TypeFail /></ChatErrorBoundary>); });
    expect(warn).toHaveBeenCalledTimes(2);
    expect(JSON.stringify(warn.mock.calls)).not.toContain('private text');

    act(() => { root.render(<ChatErrorBoundary resetKey={5}><Child fail={false} /></ChatErrorBoundary>); });
    expect(container.textContent).toBe('child ok');

    // After a successful render the same failure is reported again.
    act(() => { root.render(<ChatErrorBoundary resetKey={6}><TypeFail /></ChatErrorBoundary>); });
    expect(warn).toHaveBeenCalledTimes(3);

    act(() => root.unmount());
  });
});
