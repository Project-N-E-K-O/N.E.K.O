import { act, fireEvent, render } from '@testing-library/react';
import App from './App';
import { parseChatMessage, type ChatMessage } from './message-schema';

const SCROLL_HEIGHT = 1200;
const CLIENT_HEIGHT = 300;

function makeMessages(count: number, text = 'history row'): ChatMessage[] {
  return Array.from({ length: count }, (_, index) => parseChatMessage({
    id: `scroll-${index}`,
    role: index % 2 === 0 ? 'assistant' : 'user',
    author: index % 2 === 0 ? 'Neko' : 'You',
    time: '10:00',
    createdAt: index,
    blocks: [{ type: 'text', text: `${text} ${index}` }],
    status: 'sent',
  }));
}

function appendMessage(messages: ChatMessage[], message: ChatMessage): ChatMessage[] {
  return [...messages, message];
}

/** Flush the animation frame the list writes its scroll offset in. */
async function flushFrame() {
  await act(async () => {
    await new Promise<void>((resolve) => {
      window.requestAnimationFrame(() => resolve());
    });
  });
}

describe('MessageList tail following', () => {
  const scrollTopByElement = new WeakMap<HTMLElement, number>();
  const scrollHeightByElement = new WeakMap<HTMLElement, number>();
  const scrollHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight');
  const clientHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');
  const scrollTopDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollTop');

  beforeEach(() => {
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get() {
        const overridden = scrollHeightByElement.get(this);
        if (typeof overridden === 'number') return overridden;
        return this.classList?.contains('message-list') ? SCROLL_HEIGHT : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get() {
        return this.classList?.contains('message-list') ? CLIENT_HEIGHT : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
      configurable: true,
      get() {
        return scrollTopByElement.get(this) ?? 0;
      },
      set(value: number) {
        scrollTopByElement.set(this, value);
      },
    });
  });

  afterEach(() => {
    if (scrollHeightDescriptor) Object.defineProperty(HTMLElement.prototype, 'scrollHeight', scrollHeightDescriptor);
    else Reflect.deleteProperty(HTMLElement.prototype, 'scrollHeight');
    if (clientHeightDescriptor) Object.defineProperty(HTMLElement.prototype, 'clientHeight', clientHeightDescriptor);
    else Reflect.deleteProperty(HTMLElement.prototype, 'clientHeight');
    if (scrollTopDescriptor) Object.defineProperty(HTMLElement.prototype, 'scrollTop', scrollTopDescriptor);
    else Reflect.deleteProperty(HTMLElement.prototype, 'scrollTop');
  });

  function listElement(): HTMLElement {
    const list = document.querySelector<HTMLElement>('.message-list');
    if (!list) throw new Error('message list is missing');
    return list;
  }

  it('shows the newest message when a whole history arrives at once', async () => {
    const { rerender } = render(<App chatSurfaceMode="full" messages={[]} />);
    await flushFrame();

    const messages = makeMessages(6);
    rerender(<App chatSurfaceMode="full" messages={messages} />);
    await flushFrame();

    expect(listElement().scrollTop).toBe(SCROLL_HEIGHT);
  });

  it('keeps the reader in place while a bubble streams', async () => {
    const messages = makeMessages(6);
    const { rerender } = render(<App chatSurfaceMode="full" messages={messages} />);
    await flushFrame();

    const list = listElement();
    list.scrollTop = 400;
    fireEvent.scroll(list);
    await flushFrame();

    const streamed = messages.map((message, index) => (
      index === messages.length - 1
        ? { ...message, blocks: [{ type: 'text' as const, text: 'history row with more text' }] }
        : message
    ));
    rerender(<App chatSurfaceMode="full" messages={streamed} />);
    await flushFrame();

    expect(listElement().scrollTop).toBe(400);
  });

  it.each([[6, 1], [6, 2], [50, 1], [50, 2], [50, 51]])(
    'keeps the reader in place when Neko appends to %i messages in a batch of %i',
    async (count, batchSize) => {
      const messages = makeMessages(count);
      const { rerender } = render(<App chatSurfaceMode="full" messages={messages} />);
      await flushFrame();

      const list = listElement();
      list.scrollTop = 400;
      fireEvent.scroll(list);
      await flushFrame();

      const replies = Array.from({ length: batchSize }, (_, index) => parseChatMessage({
        id: `scroll-reply-${index}`,
        role: 'assistant',
        author: 'Neko',
        time: '10:01',
        createdAt: 99 + index,
        blocks: [{ type: 'text', text: 'a fresh reply' }],
        status: 'sent',
      }));
      rerender(<App chatSurfaceMode="full" messages={[...messages, ...replies]} />);
      await flushFrame();

      expect(listElement().scrollTop).toBe(400);
    },
  );

  it.each([6, 50])('returns to the tail when the reader sends a message with %i messages', async (count) => {
    const messages = makeMessages(count);
    const { rerender } = render(<App chatSurfaceMode="full" messages={messages} />);
    await flushFrame();

    const list = listElement();
    list.scrollTop = 400;
    fireEvent.scroll(list);
    await flushFrame();

    const sent = parseChatMessage({
      id: 'scroll-sent',
      role: 'user',
      author: 'You',
      time: '10:01',
      createdAt: 99,
      blocks: [{ type: 'text', text: 'my own message' }],
      status: 'sent',
    });
    const reply = parseChatMessage({
      id: 'scroll-immediate-reply',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 100,
      blocks: [{ type: 'text', text: 'a reply in the same batch' }],
      status: 'sent',
    });
    rerender(<App chatSurfaceMode="full" messages={[...messages, sent, reply]} />);
    await flushFrame();

    expect(listElement().scrollTop).toBe(SCROLL_HEIGHT);
  });

  it('follows a replacement history that has the same number of messages', async () => {
    const messages = makeMessages(50);
    const { rerender } = render(<App chatSurfaceMode="full" messages={messages} />);
    await flushFrame();

    const list = listElement();
    list.scrollTop = 400;
    fireEvent.scroll(list);
    await flushFrame();

    const replacement = makeMessages(50, 'replacement row')
      .map(message => ({ ...message, id: `replacement-${message.id}` }));
    rerender(<App chatSurfaceMode="full" messages={replacement} />);
    await flushFrame();
    expect(list.scrollTop).toBe(SCROLL_HEIGHT);
  });

  it('keeps following when the list grows between the scroll and its event', async () => {
    const messages = makeMessages(6);
    const { rerender } = render(<App chatSurfaceMode="full" messages={messages} />);
    await flushFrame();

    const list = listElement();
    expect(list.scrollTop).toBe(SCROLL_HEIGHT);

    // The container grew after the write, so the scroll event the write
    // produced now arrives with a large distance to the bottom. That is still
    // our own scroll, not the reader leaving the tail.
    scrollHeightByElement.set(list, 2000);
    fireEvent.scroll(list);
    await flushFrame();

    rerender(<App chatSurfaceMode="full" messages={appendMessage(messages, parseChatMessage({
      id: 'scroll-late-reply',
      role: 'assistant',
      author: 'Neko',
      time: '10:02',
      createdAt: 100,
      blocks: [{ type: 'text', text: 'a reply that arrives while following' }],
      status: 'sent',
    }))} />);
    await flushFrame();

    expect(listElement().scrollTop).toBe(2000);
  });
});
