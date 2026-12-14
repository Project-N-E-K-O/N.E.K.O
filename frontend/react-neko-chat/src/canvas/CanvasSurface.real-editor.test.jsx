import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act, fireEvent, render, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import CanvasSurface from './CanvasSurface';
import { fakeNativeDesk, sampleMaterial, textBytes } from './workdesk.test-support';

// Keep real React Flow and CodeMirror: a node hidden during remeasurement loses
// native browser focus even when no editor DOM is removed or explicitly blurred.
beforeAll(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  Range.prototype.getClientRects = () => [];
  Range.prototype.getBoundingClientRect = () => new DOMRect();
  window.eval(readFileSync(resolve(process.cwd(), '../../static/canvas/vendor/codemirror/codemirror.js'), 'utf8'));
});
afterEach(() => { delete window.nekoCanvasDesk; delete window.nekoCanvasFiles; });

it('can rescue retained bytes when real CodeMirror loads but cannot restore its saved session', async () => {
  const material = sampleMaterial({ editorState: { version: 1, state: { doc: 'original', history: {} } } });
  const native = fakeNativeDesk([material]), api = native.api('session-failure'); window.nekoCanvasDesk = api;
  const exportCopy = vi.fn(async () => ({ status: 'cancelled' })); window.nekoCanvasFiles = { exportCopy };
  const view = render(<CanvasSurface state={{ context: 'viewport', active: true,
    bounds: { x: 0, y: 0, width: 1000, height: 900 } }} />);
  await waitFor(() => expect(view.getByRole('status').textContent).toContain('could not be opened'));
  const style = document.createElement('style'); style.textContent = readFileSync(resolve(process.cwd(), 'src/canvas/canvas.css'), 'utf8');
  document.head.append(style);
  try {
    const retry = view.getByRole('button', { name: 'Retry' }), gate = view.container.querySelector('.nk-canvas-edit-gate');
    expect(Number(getComputedStyle(retry).zIndex)).toBeGreaterThan(Number(getComputedStyle(gate).zIndex));
  } finally { style.remove(); }
  fireEvent.click(view.getByRole('button', { name: 'Export copy…' }));
  await waitFor(() => expect(exportCopy).toHaveBeenCalledOnce());
  expect(exportCopy).toHaveBeenCalledWith(expect.objectContaining({ bytes: new Uint8Array(material.bytes) }));
  expect(api.claim).not.toHaveBeenCalled(); expect(native.state().materials[0].bytes).toEqual(material.bytes); view.unmount();
});

it('offers retry when a later remote revision fails real CodeMirror restoration', async () => {
  const native = fakeNativeDesk(), remote = native.api('remote'); window.nekoCanvasDesk = native.api('local');
  const view = render(<CanvasSurface state={{ context: 'viewport', active: true,
    bounds: { x: 0, y: 0, width: 1000, height: 900 } }} />);
  await waitFor(() => expect(view.container.querySelector('neko-inline-code')?.view).toBeTruthy());
  await act(async () => {
    const { claimId } = await remote.claim('one-material');
    await remote.updateContent('one-material', { claimId, baseRevision: 0, bytes: new Uint8Array(textBytes('new')),
      dirty: true, editorState: { version: 1, state: { doc: 'new', history: {} } } });
  });
  expect(await view.findByRole('button', { name: 'Retry' })).toBeInTheDocument();
  expect(view.getByRole('status').textContent).toContain('could not be opened');
  expect(window.nekoCanvasDesk.updateContent).not.toHaveBeenCalled();
  view.unmount();
});

it('requires keyboard activation before real CodeMirror editing and relocks after another view takes ownership', async () => {
  const native = fakeNativeDesk(); window.nekoCanvasDesk = native.api('keyboard');
  const view = render(<CanvasSurface state={{ context: 'viewport', active: true,
    bounds: { x: 0, y: 0, width: 1000, height: 900 } }} />);
  await waitFor(() => expect(view.container.querySelector('neko-inline-code')?.view).toBeTruthy());
  const editor = view.container.querySelector('neko-inline-code');
  expect(editor.view.state.readOnly).toBe(true); expect(editor.view.contentDOM.getAttribute('contenteditable')).toBe('false');
  fireEvent.keyDown(view.container.querySelector('.nk-canvas-edit-gate'), { key: 'Enter' });
  await waitFor(() => expect(editor.view.state.readOnly).toBe(false));
  // Keyboard activation must land focus in the now-writable editor.
  await waitFor(() => expect(document.activeElement).toBe(editor.view.contentDOM));
  await act(async () => { editor.view.dispatch({ changes: { from: 0, insert: 'kept ' } }); });
  await waitFor(() => expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('kept original'));
  await act(async () => { await native.api('other').claim('one-material'); });
  await waitFor(() => expect(editor.view.state.readOnly).toBe(true));
  expect(editor.value).toBe('kept original'); expect(view.container.querySelector('.nk-canvas-edit-gate')).not.toBeNull(); view.unmount();
});

it.each([['mixed CRLF/LF', 'a\r\nb\nc'], ['CR-only', 'a\rb\rc']])('keeps %s text bytes unchanged after selection checkpoints and export', async (_name, text) => {
  const material = sampleMaterial({ bytes: textBytes(text) });
  const native = fakeNativeDesk([material]); window.nekoCanvasDesk = native.api('line-endings');
  const exportCopy = vi.fn(async () => ({ status: 'cancelled' })); window.nekoCanvasFiles = { exportCopy };
  const view = render(<CanvasSurface state={{ context: 'viewport', active: true,
    bounds: { x: 0, y: 0, width: 1000, height: 900 } }} />);
  await waitFor(() => expect(view.container.querySelector('neko-inline-code')?.view).toBeTruthy());
  fireEvent.keyDown(view.container.querySelector('.nk-canvas-edit-gate'), { key: 'Enter' });
  const editor = view.container.querySelector('neko-inline-code');
  await waitFor(() => expect(editor.view.state.readOnly).toBe(false));
  const update = vi.mocked(window.nekoCanvasDesk.updateReadingState); update.mockClear();
  await act(async () => { editor.view.dispatch({ selection: { anchor: 3 } }); });
  await waitFor(() => expect(update).toHaveBeenCalled());
  expect(window.nekoCanvasDesk.updateContent).not.toHaveBeenCalled();
  expect(native.state().materials[0].editorState.state.doc).toBeUndefined();
  expect(new TextDecoder().decode(new Uint8Array(native.state().materials[0].bytes))).toBe(text);
  fireEvent.click(view.getByRole('button', { name: 'Export copy…' }));
  await waitFor(() => expect(exportCopy).toHaveBeenCalledOnce());
  expect(new TextDecoder().decode(exportCopy.mock.calls[0][0].bytes)).toBe(text); view.unmount();
});

it('restores the saved CodeMirror session of a CR-only file whose session document uses LF', async () => {
  const material = sampleMaterial({ bytes: textBytes('a\rb\rc'),
    editorState: { version: 1, state: { doc: 'a\nb\nc', selection: { ranges: [{ anchor: 3, head: 3 }], main: 0 } } } });
  window.nekoCanvasDesk = fakeNativeDesk([material]).api('cr-session');
  const view = render(<CanvasSurface state={{ context: 'viewport', active: true,
    bounds: { x: 0, y: 0, width: 1000, height: 900 } }} />);
  await waitFor(() => expect(view.container.querySelector('neko-inline-code')?.view).toBeTruthy());
  const editor = view.container.querySelector('neko-inline-code');
  await waitFor(() => expect(editor.view.state.selection.main.anchor).toBe(3));
  expect(editor.value).toBe('a\nb\nc'); view.unmount();
});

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
  const hidden = [];
  const observer = new MutationObserver(records => { for (const record of records) {
    if (/visibility:\s*hidden/.test(record.oldValue || '') || node.style.visibility === 'hidden') hidden.push(record.oldValue);
  } });
  observer.observe(node, { attributes: true, attributeFilter: ['style'], attributeOldValue: true });
  await act(async () => { editor.view.focus(); editor.view.dispatch({ changes: { from: 0, insert: 'current ' }, selection: { anchor: 8 } }); });
  await waitFor(() => expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('current original'));
  observer.disconnect(); expect(hidden).toEqual([]);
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
  fireEvent(window, mouse('mouseup', 465, 0));
  await waitFor(() => expect(native.state().materials[0].position)
    .toEqual({ x: before.position.x + 156, y: before.position.y }));
  const after = native.state().materials[0];
  expect([after.width, after.height, after.bytes]).toEqual([before.width, before.height, before.bytes]);
  view.unmount();
});
