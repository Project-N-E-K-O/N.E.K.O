import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import App from '../App';
import { ChatScreenVisibilityProvider, useChatScreenVisibility } from './ChatScreenVisibility';
import { MinimizedChatMessageReport } from './MinimizedChatMessageReport';
import { getCompactMessagePreview } from '../compact/message-preview';
import { parseChatMessage, parseChatWindowProps } from '../message-schema';

function reply(id: string, turnId: string, text: string) {
  return parseChatMessage({
    id, turnId, role: 'assistant', author: 'Neko', time: '12:00',
    blocks: [{ type: 'text', text }],
  });
}

function ClearScreen() {
  const { clearScreen } = useChatScreenVisibility();
  return <button onClick={clearScreen}>Clear screen</button>;
}

it('reports the full latest turn from the minimized chat root', () => {
  const onMinimizedChatMessageChange = vi.fn();
  const props = parseChatWindowProps({
    chatSurfaceMode: 'minimized', onMinimizedChatMessageChange,
    messages: [
      reply('previous', 'previous-turn', 'Already read'),
      reply('first', 'current-turn', 'First paragraph'),
      reply('yui-guide-between-replies', 'guide-turn', 'Interleaved tutorial'),
      reply('second', 'current-turn', 'Second paragraph\n\nAfter a blank line'),
      reply('yui-guide-test', 'guide-turn', 'Tutorial'),
    ],
  });
  render(<App {...props} />);
  expect(onMinimizedChatMessageChange).toHaveBeenLastCalledWith({
    key: 'turn:current-turn', text: 'First paragraph\nSecond paragraph\n\nAfter a blank line',
  });
});

it('keeps a cleared reply and its later fragments out of the preview', () => {
  const first = reply('first', 'current-turn', 'First paragraph');
  const later = reply('second', 'current-turn', 'Later paragraph');
  const onChange = vi.fn();
  const view = (messages: ReturnType<typeof reply>[]) => (
    <ChatScreenVisibilityProvider messages={messages}>
      <ClearScreen />
      <MinimizedChatMessageReport messages={messages} onChange={onChange} />
    </ChatScreenVisibilityProvider>
  );
  const ui = render(view([first]));
  fireEvent.click(screen.getByRole('button', { name: 'Clear screen' }));
  ui.rerender(view([first, later]));
  expect(onChange.mock.calls).toEqual([[{ key: 'turn:current-turn', text: 'First paragraph' }], [null]]);
});

// The page the chat lives on provides the splitter (app-shell).
afterEach(() => { delete (window as { appChatTextUtils?: unknown }).appChatTextUtils; });

it('leaves code blocks and tables to the open chat', async () => {
  (await import('../../../app-shell/src/chat/app-chat-text-utils')).init();
  const onChange = vi.fn();
  const last = () => onChange.mock.lastCall?.[0]?.text;
  const ui = render(<MinimizedChatMessageReport messages={[]} onChange={onChange} />);
  const show = (text: string, extra = {}) => {
    ui.rerender(<MinimizedChatMessageReport messages={[{ ...reply('m', `turn-${text.length}`, text), ...extra }]} onChange={onChange} />);
    return last();
  };
  const table = '| 店 | 价格 |\n|---|---|\n| 河边 | 18 |';
  expect(show(`先装依赖。\n\n\`\`\`bash\nnpm i\n\`\`\`\n\n改 \`a.ts\`。\n\n${table}\n\n好了。\n还有一行。`)).toBe('先装依赖。\n\n改 a.ts。\n\n好了。\n还有一行。');
  expect(show(table)).toBe("It's in the chat");
  // What she says may differ from what the bubble in the chat shows; the same goes for it.
  expect(show('正文', { spokenStreamText: '念的。\n```js\nx\n```\n摘要。' })).toBe('念的。\n\n摘要。');
  // A turn may be several messages: the sentence is for one without any words, and comes once.
  const turn = (...texts: string[]) => {
    ui.rerender(<MinimizedChatMessageReport messages={texts.map((text, i) => reply(`t${i}`, `turn-${texts.join()}`, text))} onChange={onChange} />);
    return last();
  };
  expect(turn('我查一下。', table)).toBe('我查一下。');
  expect(turn(table, table)).toBe("It's in the chat");
  const blocks = (...texts: string[]) => texts.map((text) => ({ type: 'text' as const, text }));
  expect(show('several blocks', { blocks: blocks('先装依赖。', table, '好了。') })).toBe('先装依赖。\n好了。');
  expect(show('only tables', { blocks: blocks(table, table) })).toBe("It's in the chat");
  expect(show('an empty block', { blocks: blocks('', table, ' ') })).toBe("It's in the chat");
  // While it is still arriving, a row that may become a table is not shown yet.
  expect(show('两个都行。\n| 甲 | 乙 |', { status: 'streaming' })).toBe('两个都行。');
  // Nor does it say where the code is: the words that follow would have to replace that.
  const arriving = (text: string) => getCompactMessagePreview([{ ...reply('m', 't', text), status: 'streaming' }])?.text;
  expect(arriving('```js\nconst a = 1;')).toBeUndefined();
  expect(arriving('```js\nconst a = 1;\n```\n好了。')).toBe('好了。');
  expect(show('两个都行。\n| 甲 | 乙 | ')).toBe('两个都行。\n| 甲 | 乙 |');
});
