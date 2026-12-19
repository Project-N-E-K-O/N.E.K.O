import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import App from '../App';
import { ChatScreenVisibilityProvider, useChatScreenVisibility } from './ChatScreenVisibility';
import { MinimizedChatMessageReport } from './MinimizedChatMessageReport';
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
