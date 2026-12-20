import { act, renderHook } from '@testing-library/react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useCompactSurfaceResize } from './useCompactSurfaceResize';

const request = 'neko:compact-surface-resize-request';
const readRequest = vi.fn();
const onResize = (event: Event) => readRequest((event as CustomEvent).detail);

function mountResize(frameVisible = true) {
  const shell = document.createElement('div');
  const frame = document.createElement('div');
  frame.className = 'compact-chat-surface-frame';
  if (frameVisible) shell.appendChild(frame);
  vi.spyOn(shell, 'getBoundingClientRect').mockReturnValue(new DOMRect(8, 10, 480, 70));
  vi.spyOn(frame, 'getBoundingClientRect').mockReturnValue(new DOMRect(21, 36, 460, 54));
  vi.stubGlobal('screenX', 1400);
  vi.stubGlobal('screenY', 250);
  vi.stubGlobal('innerWidth', 1200);
  vi.stubGlobal('innerHeight', 900);
  window.addEventListener(request, onResize);
  const { result } = renderHook(() => useCompactSurfaceResize({
    compactInputShellRef: { current: shell }, isCompactSurface: true,
  }));
  const pointer = (screenX: number) => ({
    pointerId: 1, pointerType: 'mouse', button: 0, screenX, currentTarget: shell,
    preventDefault() {}, stopPropagation() {},
  }) as ReactPointerEvent<HTMLDivElement>;
  return {
    down: () => act(() => result.current.handleCompactSurfaceResizePointerDown('right', pointer(500))),
    move: () => act(() => result.current.handleCompactSurfaceResizePointerMove(pointer(520))),
  };
}

afterEach(() => {
  window.removeEventListener(request, onResize);
  readRequest.mockClear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('desktop compact resize origin', () => {
  it.each(['pet', 'screen', 'game'])('anchors to the %s view across a host move', hostKind => {
    const getGeometry = vi.fn(() => ({ hostKind, bounds: { x: -1000, y: -200 } }));
    vi.stubGlobal('nekoDesktopHost', { chatSurface: { getGeometry } });
    const resize = mountResize();
    resize.down();
    expect(readRequest).toHaveBeenCalledWith(expect.objectContaining({
      phase: 'start', screenRect: expect.objectContaining({ left: -979, top: -164, width: 460 }),
    }));
    getGeometry.mockReturnValue({ hostKind, bounds: { x: 200, y: 300 } });
    resize.move();
    expect(getGeometry).toHaveBeenCalledTimes(1);
    expect(readRequest).toHaveBeenLastCalledWith(expect.objectContaining({
      phase: 'move', screenRect: expect.objectContaining({ left: -979, top: -164, width: 480 }),
    }));
  });

  it('uses the shell when the frame has not mounted yet', () => {
    vi.stubGlobal('nekoDesktopHost', { chatSurface: { getGeometry: () => ({ hostKind: 'pet', bounds: { x: 0, y: 0 } }) } });
    mountResize(false).down();
    expect(readRequest).toHaveBeenCalledWith(expect.objectContaining({
      screenRect: expect.objectContaining({ left: 8, top: 10 }),
    }));
  });

  it.each([
    ['legacy browser', undefined],
    ['standalone desktop', () => ({ hostKind: 'standalone', bounds: { x: 1, y: 2 } })],
    ['invalid snapshot', () => ({ hostKind: 'pet', bounds: { x: NaN, y: 20 } })],
    ['unavailable bridge', () => { throw new Error('unavailable'); }],
  ] as const)('keeps native fallback for %s', (_description, getGeometry) => {
    if (getGeometry) vi.stubGlobal('nekoDesktopHost', { chatSurface: { getGeometry } });
    mountResize().down();
    expect(readRequest).toHaveBeenCalledWith(expect.objectContaining({
      screenRect: expect.objectContaining({ left: 1421, top: 286 }),
    }));
  });
});
