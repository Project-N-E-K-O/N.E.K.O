import React from 'react';
import { createRoot, type Root } from 'react-dom/client';
import CanvasSurface from './CanvasSurface';
import type { CanvasHostState } from './contracts';

const roots = new WeakMap<HTMLElement, Root>();
function CanvasMount({ state, onReady }: { state: CanvasHostState; onReady?: (error?: unknown) => void }) {
  return <CanvasSurface state={state} onReady={onReady} />;
}

// A rendering boundary in the shared transparent host's material viewport. It owns no
// BrowserWindow, WebSocket, chat state, or full-window input capture.
export function mountCanvasSurface(container: HTMLElement, state: CanvasHostState, onReady?: (error?: unknown) => void): void {
  let root = roots.get(container);
  if (!root) {
    container.style.pointerEvents = 'none';
    container.classList.add('nk-canvas-root');
    root = createRoot(container);
    roots.set(container, root);
  }
  root.render(<React.StrictMode><CanvasMount state={state} onReady={onReady} /></React.StrictMode>);
}

export function unmountCanvasSurface(container: HTMLElement): void {
  const root = roots.get(container);
  if (!root) return;
  root.unmount();
  roots.delete(container);
  container.classList.remove('nk-canvas-root');
}
