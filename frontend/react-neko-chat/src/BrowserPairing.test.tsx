import { act, fireEvent, render, screen } from '@testing-library/react';
import App from './App';
import BrowserPairing from './BrowserPairing';

const code = 'a'.repeat(43);
const send = vi.fn(() => true);
const pairing = () => (window as unknown as Window & {
  nekoBrowserPairing: { receive: (frame: object) => void; reset: () => void };
}).nekoBrowserPairing;
const receive = (frame: object) => act(() => pairing().receive(frame));
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const open = () => receive({ state: 'unpaired', prompt: true });
const begin = () => {
  click('Generate pairing code');
  receive({ state: 'pending', code, expiresIn: 300_000 });
};

beforeEach(() => {
  vi.stubGlobal('appWebSocket', { sendBrowserPairing: send });
  // jsdom does not implement the native modal layer.
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  send.mockClear();
});

it.each(['compact', 'full'] as const)('handles /neko pair locally in %s chat', async mode => {
  const submit = vi.fn();
  render(<App chatSurfaceMode={mode} compactChatState="input" onComposerSubmit={submit} />);
  const input = screen.getByPlaceholderText('Type a message...');
  fireEvent.change(input, { target: { value: ' /neko pair ' } });
  await act(async () => { fireEvent.submit(input.closest('form')!); });
  expect(send).toHaveBeenCalledExactlyOnceWith('status');
  expect(submit).not.toHaveBeenCalled();
  expect(input).toHaveValue('');
  receive({ state: 'unpaired' });
  expect(screen.getByRole('button', { name: 'Generate pairing code' })).toBeVisible();
});

it('opens the invitation prompt without creating a code and clears it on success', () => {
  render(<BrowserPairing />);
  open();
  expect(send).not.toHaveBeenCalled();
  expect(screen.queryByRole('textbox')).toBeNull();
  begin();
  expect(screen.getByRole('textbox')).toHaveValue(code);
  receive({ state: 'paired' });
  expect(screen.queryByRole('textbox')).toBeNull();
  expect(screen.getByRole('status')).toHaveTextContent('/neko watch');
  click('Unpair');
  click('Cancel');
  expect(send.mock.calls).toEqual([['begin']]);
  click('Unpair');
  click('Unpair');
  expect(send).toHaveBeenLastCalledWith('forget');
  receive({ state: 'unpaired' });
  expect(screen.getByRole('button', { name: 'Generate pairing code' })).toBeVisible();
});

it('expires the displayed code and allows a fresh user request', () => {
  vi.useFakeTimers();
  render(<BrowserPairing />);
  open();
  begin();
  act(() => vi.advanceTimersByTime(300_000));
  expect(screen.queryByRole('textbox')).toBeNull();
  click('Generate pairing code');
  expect(send).toHaveBeenCalledTimes(2);
});

it.each(['cancel', 'closed', 'switch', 'disconnected'])('drops local data on %s and ignores delayed updates', reason => {
  render(<BrowserPairing />);
  open();
  begin();
  if (reason === 'cancel') click('Cancel');
  if (reason === 'closed') act(() => { window.dispatchEvent(new Event('react-chat-window:closed')); });
  if (reason === 'switch') act(() => {
    window.dispatchEvent(new CustomEvent('chat-avatar-display-updated', { detail: { reason: 'switch-start' } }));
  });
  if (reason === 'disconnected') act(() => pairing().reset());
  expect(screen.queryByRole('dialog')).toBeNull();
  receive({ state: 'pending', code, expiresIn: 300_000 });
  receive({ state: 'paired' });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(send.mock.calls).toEqual(reason === 'disconnected' ? [['begin']] : [['begin'], ['cancel']]);
});
