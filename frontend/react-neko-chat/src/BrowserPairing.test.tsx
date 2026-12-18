import { act, fireEvent, render, screen } from '@testing-library/react';
import App from './App';
import geometrySource from '../../../static/app/app-react-chat-window/geometry-and-messages.js?raw';
import BrowserPairing from './BrowserPairing';

const code = 'a'.repeat(43);
const original = '1'.repeat(32);
const replacement = '2'.repeat(32);
const send = vi.fn((_op: string, _requestId: string, _pairingId?: string) => true);
const lastId = () => send.mock.calls[send.mock.calls.length - 1]?.[1];
const pairing = () => (window as unknown as Window & {
  nekoBrowserPairing: { open: () => void; receive: (frame: object) => void; reset: () => void };
}).nekoBrowserPairing;
const receive = (frame: object) => act(() => pairing().receive({ request_id: lastId(), ...frame }));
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
  expect(send).toHaveBeenCalledExactlyOnceWith('status', expect.any(String));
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
  receive({ state: 'paired', pairing_id: original });
  expect(screen.queryByRole('textbox')).toBeNull();
  expect(screen.getByRole('status')).toHaveTextContent('/neko watch');
  expect(screen.getByRole('status')).toHaveTextContent(/Wait for the extension.*\/neko watch/);
  click('Unpair');
  click('Cancel');
  expect(send.mock.calls.map(([op]) => op)).toEqual(['begin']);
  click('Unpair');
  click('Unpair');
  expect(send).toHaveBeenLastCalledWith('forget', expect.any(String), original);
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
  expect(send.mock.calls.map(([op]) => op)).toEqual(reason === 'disconnected' ? ['begin'] : ['begin', 'cancel']);
});

it('includes the body portal in desktop bounds and hit rectangles only while visible', () => {
  const { container } = render(<BrowserPairing />);
  const parts = {
    $: () => container,
    isHomeCompactMinimizeBallRoute: () => true,
    isCompactHomeMinimizeBallEnabled: () => true,
    getElectronCompactLayoutOverride: () => null,
    getCurrentChatSurfaceMode: () => 'compact',
    getCurrentCompactChatState: () => 'input',
    isElectronCompactExternalBallEnabled: () => false,
    normalizeCompactDomRect: (rect: DOMRect) => rect,
    syncCompactInteractionGeometry: () => {},
  };
  const host = {
    __appReactChatWindowParts: parts, dispatchEvent: vi.fn(), getComputedStyle: window.getComputedStyle,
    __nekoCompactInteractionGeometry: {},
  };
  // Exercise the real desktop collector; jsdom only supplies the element's layout.
  new Function('window', geometrySource)(host);
  function snapshot() {
    parts.syncCompactInteractionGeometry();
    return host.__nekoCompactInteractionGeometry;
  }
  open();
  const dialog = screen.getByRole('dialog');
  expect(container.contains(dialog)).toBe(false);
  const rect = new DOMRect(24, 50, 310, 201);
  vi.spyOn(dialog, 'getBoundingClientRect').mockReturnValue(rect);
  expect(snapshot()).toMatchObject({
    surfaceUnion: { left: 24, top: 50, width: 310, height: 201 },
    extraIslandItems: [{ kind: 'browserPairing', interactive: true }],
    surfaceHitRects: [rect], extraIslandNativeRects: [rect],
  });
  click('Close');
  expect(snapshot()).toMatchObject({ surfaceUnion: null, surfaceHitRects: [], extraIslandNativeRects: [] });
});

it('ignores replies from a previous dialog after closing and reopening', () => {
  vi.useFakeTimers();
  render(<BrowserPairing />);
  open();
  begin();
  const oldBegin = lastId();
  click('Cancel');
  const cancel = lastId();
  act(() => pairing().open());
  const status = lastId();
  receive({ state: 'unpaired' });
  begin();
  receive({ state: 'unpaired', request_id: cancel });
  receive({ state: 'pending', request_id: status });
  receive({ state: 'paired', request_id: oldBegin });
  expect(screen.getByRole('textbox')).toHaveValue(code);
  act(() => vi.advanceTimersByTime(300_000));
  expect(screen.getByRole('status')).toHaveTextContent('expired');
});

it('allows retry after an unpair failed and only reports success after confirmation', () => {
  render(<BrowserPairing />);
  act(() => pairing().open());
  receive({ state: 'paired', pairing_id: original });
  click('Unpair');
  click('Unpair');
  receive({ state: 'forget_failed', pairing_id: original });
  expect(screen.getByRole('status')).toHaveTextContent('restart');
  expect(screen.queryByRole('button', { name: 'Generate pairing code' })).toBeNull();
  click('Unpair');
  expect(send.mock.calls.map(([op]) => op)).toEqual(['status', 'forget', 'forget']);
  expect(send).toHaveBeenLastCalledWith('forget', expect.any(String), original);
  receive({ state: 'unpaired' });
  expect(screen.getByRole('button', { name: 'Generate pairing code' })).toBeVisible();
});

it('refreshes a changed pairing without reusing the previous confirmation', () => {
  vi.useFakeTimers();
  render(<BrowserPairing />);
  act(() => pairing().open());
  receive({ state: 'paired', pairing_id: original });
  click('Unpair');
  click('Unpair');
  act(() => vi.advanceTimersByTime(8_000));
  click('Unpair');
  expect(send.mock.calls.slice(1).map(call => call[2])).toEqual([original, original]);
  receive({ state: 'changed' });
  expect(screen.queryByRole('button', { name: 'Unpair' })).toBeNull();
  click('Refresh status');
  receive({ state: 'paired', pairing_id: replacement });
  click('Unpair');
  expect(send.mock.calls.map(([op]) => op)).toEqual(['status', 'forget', 'forget', 'status']);
  click('Unpair');
  expect(send).toHaveBeenLastCalledWith('forget', expect.any(String), replacement);
});

it.each(['paired', 'forget_failed'])('requires a refresh before unpairing an unversioned %s', state => {
  render(<BrowserPairing />);
  act(() => pairing().open());
  receive({ state });
  expect(screen.queryByRole('button', { name: 'Unpair' })).toBeNull();
  click('Refresh status');
  expect(send.mock.calls.map(([op]) => op)).toEqual(['status', 'status']);
});

it.each([['/neko watch', 'text'], ['hello', 'dots']])('only settles a handled watch invitation (%s)', async (text, after) => {
  vi.useFakeTimers();
  const submit = vi.fn();
  const { container } = render(<App compactChatState="input" onComposerSubmit={submit} />);
  const input = screen.getByPlaceholderText('Type a message...');
  fireEvent.change(input, { target: { value: text } });
  fireEvent.submit(input.closest('form')!);
  expect(submit).toHaveBeenCalledOnce();
  await act(async () => vi.advanceTimersByTimeAsync(1200));
  const speech = container.querySelector('.compact-chat-speech');
  expect(speech).toHaveAttribute('data-speech-content', 'dots');
  act(() => { window.dispatchEvent(new Event('neko:browser-pairing-prompt')); });
  expect(speech).toHaveAttribute('data-speech-content', after);
});
