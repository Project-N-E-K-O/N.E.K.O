import { act, fireEvent, render, screen } from '@testing-library/react';
import BrowserPairing from '../src/browser/BrowserPairing';
import { getChatHostContext } from '../../app-shell/src/chat-host/context';
import { initGeometryAndMessages } from '../../app-shell/src/chat-host/geometry-and-messages';

// This Vitest integration uses the desktop host, which is not an input to the chat build.
it('includes the body portal in desktop bounds and hit rectangles only while visible', () => {
  // jsdom does not implement the native modal layer.
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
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
    dispatchEvent: vi.fn(), getComputedStyle: window.getComputedStyle,
    __nekoCompactInteractionGeometry: {},
  };
  // Exercise the real desktop collector; jsdom only supplies the element's layout.
  getChatHostContext(host, parts);
  initGeometryAndMessages(host, document);
  function snapshot() {
    parts.syncCompactInteractionGeometry();
    return host.__nekoCompactInteractionGeometry;
  }
  const hostWindow = window as unknown as Window & {
    nekoBrowserPairing: { receive: (frame: object) => void };
  };
  act(() => hostWindow.nekoBrowserPairing.receive({ state: 'unpaired', prompt: true }));
  const dialog = screen.getByRole('dialog');
  expect(container.contains(dialog)).toBe(false);
  const rect = new DOMRect(24, 50, 310, 201);
  vi.spyOn(dialog, 'getBoundingClientRect').mockReturnValue(rect);
  expect(snapshot()).toMatchObject({
    surfaceUnion: { left: 24, top: 50, width: 310, height: 201 },
    extraIslandItems: [{ kind: 'browserPairing', interactive: true }],
    surfaceHitRects: [rect], extraIslandNativeRects: [rect],
  });
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(snapshot()).toMatchObject({ surfaceUnion: null, surfaceHitRects: [], extraIslandNativeRects: [] });
});
