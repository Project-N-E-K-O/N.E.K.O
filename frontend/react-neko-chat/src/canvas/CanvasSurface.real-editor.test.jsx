import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act, fireEvent, render, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import CanvasSurface from './CanvasSurface';
import { fakeNativeDesk } from './workdesk.test-support';

// Keep real React Flow and CodeMirror: a node hidden during remeasurement loses
// native browser focus even when no editor DOM is removed or explicitly blurred.
beforeAll(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  Range.prototype.getClientRects = () => [];
  Range.prototype.getBoundingClientRect = () => new DOMRect();
  window.eval(readFileSync(resolve(process.cwd(), '../../static/canvas/vendor/codemirror/codemirror.js'), 'utf8'));
});
afterEach(() => { delete window.nekoCanvasDesk; });

it('keeps actual React Flow nodes visible while real editor notifications retain a draft', async () => {
  const native = fakeNativeDesk(); window.nekoCanvasDesk = native.api('editor');
  const view = render(<CanvasSurface state={{ context: 'viewport', active: true,
    bounds: { x: 0, y: 0, width: 1000, height: 900 } }} />);
  await waitFor(() => expect(view.container.querySelector('neko-inline-code')?.view).toBeTruthy());
  const node = view.container.querySelector('.react-flow__node');
  expect(node.style.visibility).toBe('visible');
  const gate = view.container.querySelector('.nk-canvas-edit-gate');
  fireEvent.pointerDown(gate, { button: 0, clientX: 100, clientY: 120 });
  fireEvent.pointerUp(gate, { button: 0, clientX: 100, clientY: 120 });
  await waitFor(() => expect(view.container.querySelector('.nk-canvas-edit-gate')).toBeNull());
  const editor = view.container.querySelector('neko-inline-code');
  await act(async () => { editor.view.focus(); editor.view.dispatch({ changes: { from: 0, insert: 'current ' }, selection: { anchor: 8 } }); });
  await waitFor(() => expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('current original'));
  expect(node.style.visibility).toBe('visible');
  expect(document.activeElement).toBe(editor.view.contentDOM);
  view.unmount();
});

it('retains the entire title drag when the first move reaches the release point', async () => {
  const native = fakeNativeDesk();
  window.nekoCanvasDesk = native.api('drag');
  const view = render(<CanvasSurface state={{ context: 'viewport', active: true,
    bounds: { x: 1, y: 1, width: 1000, height: 900 } }} />);
  const header = await waitFor(() => {
    const handle = view.container.querySelector('.nk-canvas-drag-handle');
    expect(handle).toBeTruthy();
    return handle;
  });
  const before = native.state().materials[0];
  const mouse = (type, x, buttons) => {
    const event = new MouseEvent(type, { bubbles: true, cancelable: true, button: 0, buttons, clientX: x, clientY: 102 });
    // D3 subscribes to the originating window during a drag.
    Object.defineProperty(event, 'view', { value: window });
    return event;
  };
  fireEvent(header, mouse('mousedown', 309, 1));
  fireEvent(window, mouse('mousemove', 465, 1));
  fireEvent(window, mouse('mousemove', 465, 1));
  fireEvent(window, mouse('mouseup', 465, 0));
  await waitFor(() => expect(native.state().materials[0].position)
    .toEqual({ x: before.position.x + 156, y: before.position.y }));
  const after = native.state().materials[0];
  expect([after.width, after.height, after.bytes]).toEqual([before.width, before.height, before.bytes]);
  view.unmount();
});
