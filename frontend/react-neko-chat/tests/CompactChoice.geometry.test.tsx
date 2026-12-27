import { act, render } from '@testing-library/react';
import App from '../src/App';
import { getChatHostContext } from '../../app-shell/src/chat-host/context';
import { initGeometryAndMessages } from '../../app-shell/src/chat-host/geometry-and-messages';
import { initYarnBall } from '../../app-shell/src/chat-host/yarn-ball';

initYarnBall();

it.each(['layout', 'timeout'])('reserves desktop space for inert choices and restores hits on %s', async (resume) => {
  vi.useFakeTimers();
  vi.stubGlobal('__nekoDesktopCompactLayout', { windowBounds: { x: 0, y: 0, width: 500, height: 160 } });
  const props = { galgameModeEnabled: true, galgameOptions: [{ label: 'A', text: 'Option A' }] };
  const view = render(<App chatSurfaceMode="minimized" {...props} />);
  const parts = {
    $: () => view.container,
    isHomeCompactMinimizeBallRoute: () => true,
    isCompactHomeMinimizeBallEnabled: () => true,
    getElectronCompactLayoutOverride: () => null,
    getCurrentChatSurfaceMode: () => 'compact',
    getCurrentCompactChatState: () => 'input',
    isElectronCompactExternalBallEnabled: () => false,
    normalizeCompactDomRect: (rect: DOMRect) => rect?.width && rect.height ? rect : null,
    syncCompactInteractionGeometry: () => {},
  };
  const host = { dispatchEvent: vi.fn(), getComputedStyle: window.getComputedStyle, __nekoCompactInteractionGeometry: {} };
  getChatHostContext(host, parts);
  initGeometryAndMessages(host, document);
  // Only React's refresh events may update the cached desktop snapshot.
  window.addEventListener('neko:compact-interaction-geometry-refresh', parts.syncCompactInteractionGeometry);
  try {
    view.rerender(<App chatSurfaceMode="compact" {...props} />);
    const option = document.querySelector('.compact-chat-choice-anchor .composer-galgame-option')!;
    const rect = { left: 30, top: 120, width: 420, height: 50, right: 450, bottom: 170 };
    vi.spyOn(option, 'getBoundingClientRect').mockReturnValue(new DOMRect(rect.left, rect.top, rect.width, rect.height));
    await act(async () => { await vi.advanceTimersByTimeAsync(1100); });
    expect(host.__nekoCompactInteractionGeometry).toMatchObject({
      surfaceUnion: rect, extraIslandNativeRects: [rect],
      extraIslandItems: [{ kind: 'choice', hitRect: null, interactive: false }],
      surfaceHitRects: [], extraIslandHitRects: [],
    });
    if (resume === 'layout') {
      act(() => { window.dispatchEvent(new CustomEvent('neko:desktop-compact-layout-change')); });
    } else {
      await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    }
    expect(host.__nekoCompactInteractionGeometry).toMatchObject({
      surfaceUnion: rect, extraIslandNativeRects: [rect],
      extraIslandItems: [{ kind: 'choice', hitRect: rect, interactive: true }],
      surfaceHitRects: [rect], extraIslandHitRects: [rect],
    });
  } finally {
    window.removeEventListener('neko:compact-interaction-geometry-refresh', parts.syncCompactInteractionGeometry);
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});
