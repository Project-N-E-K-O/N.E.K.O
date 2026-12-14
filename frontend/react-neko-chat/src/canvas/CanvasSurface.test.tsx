import { act, fireEvent, render, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import CanvasSurface from './CanvasSurface';
import type { CanvasHostState, CanvasMaterial } from './contracts';
import { loadCodeEditor, mountWord, type WordSession, type WordViewState } from './content-adapters';
import { fakeNativeDesk, sampleMaterial, textBytes } from './workdesk.test-support';

vi.mock('./content-adapters', () => ({ loadCodeEditor: vi.fn(async () => {}), mountWord: vi.fn() }));
vi.mock('@xyflow/react', async () => {
  const actual = await vi.importActual<typeof import('@xyflow/react')>('@xyflow/react');
  return { ...actual, ReactFlow: ({ nodes, nodeTypes, onNodesChange }: {
    nodes: Array<{ id: string; type: string; data: never; dragHandle: string; position: { x: number; y: number }; style: object }>;
    nodeTypes: Record<string, React.ComponentType<{ data: never }>>;
    onNodesChange(changes: object[]): void;
  }) => <div>{nodes.map(node => {
    const View = nodeTypes[node.type];
    return <div key={node.id} data-testid="material-position" data-id={node.id}
      data-position={`${node.position.x},${node.position.y}`} data-drag-handle={node.dragHandle} style={node.style}>
      <button data-testid="drag-across-display" onClick={() => onNodesChange([{ type: 'position', id: node.id,
        position: { x: 1100, y: 72 }, dragging: false }])}>test drag</button>
      <button data-testid="drag-in-progress" onClick={() => onNodesChange([{ type: 'position', id: node.id,
        position: { x: 1100, y: 72 }, dragging: true }])}>test pending drag</button><View data={node.data} />
    </div>;
  })}</div> };
});
class CodeElement extends HTMLElement {
  session: { version: number; state: { doc: string }; scroll?: object } = { version: 1, state: { doc: '' } };
  get value() { return this.querySelector('textarea')?.value || ''; }
  getSession() { return { ...this.session, state: { ...this.session.state, doc: this.value } }; }
  setSession(session: typeof this.session) { this.session = session; this.querySelector('textarea')!.value = session.state.doc; }
}
beforeAll(() => { if (!customElements.get('neko-inline-code')) customElements.define('neko-inline-code', CodeElement); });
beforeEach(() => {
  vi.stubGlobal('PointerEvent', class extends MouseEvent {
    pointerId: number; pointerType: string;
    constructor(type: string, options: PointerEventInit = {}) {
      super(type, options); this.pointerId = options.pointerId ?? 1; this.pointerType = options.pointerType ?? '';
    }
  });
  vi.stubGlobal('requestAnimationFrame', (fn: FrameRequestCallback) => setTimeout(() => fn(0), 0));
  let imageSequence = 0;
  vi.stubGlobal('URL', { createObjectURL: () => `blob:test-image-${++imageSequence}`, revokeObjectURL: vi.fn() });
  vi.mocked(mountWord).mockReset();
});
afterEach(() => { delete window.nekoCanvasFiles; delete window.nekoCanvasDesk; delete window.nekoCanvasHost; vi.unstubAllGlobals(); });
const state = (x = 0): CanvasHostState => ({ context: 'viewport', active: true, supported: true,
  bounds: { x, y: 0, width: 1000, height: 900 }, displays: [] });
async function claim(container: HTMLElement) {
  const gate = container.querySelector('.nk-canvas-edit-gate')!;
  expect(gate).not.toBeNull();
  fireEvent.pointerDown(gate, { button: 0, pointerId: 1, clientX: 100, clientY: 120 });
  fireEvent.pointerUp(gate, { button: 0, pointerId: 1, clientX: 100, clientY: 120 });
  await waitFor(() => expect(container.querySelector('.nk-canvas-edit-gate')).toBeNull());
}
async function readyCode(container: HTMLElement) {
  await waitFor(() => expect(container.querySelector('neko-inline-code textarea')).not.toBeNull());
  return container.querySelector('neko-inline-code') as CodeElement;
}

it('reports initialization failure rather than readiness and acknowledges a successful retry', async () => {
  const native = fakeNativeDesk(), api = native.api('initialization'), getState = api.getState;
  const failure = Error('workdesk_read_failed');
  api.getState = vi.fn().mockRejectedValueOnce(failure).mockImplementation(getState);
  window.nekoCanvasDesk = api; const onReady = vi.fn();
  const view = render(<CanvasSurface showAdd state={state()} onReady={onReady} />);
  await waitFor(() => expect(onReady).toHaveBeenCalledExactlyOnceWith(failure));
  expect(within(view.container).getByRole('button', { name: 'Add material' })).toBeDisabled();
  fireEvent.click(within(view.container).getByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(onReady).toHaveBeenLastCalledWith(undefined));
  expect(within(view.container).getByRole('button', { name: 'Add material' })).not.toBeDisabled(); view.unmount();
});

it.each(['text', 'word'] as const)('exports retained %s bytes without claiming when its editor cannot load', async kind => {
  const bytes = new Uint8Array([0xff, 0xfe, 0x80]).buffer;
  const material = sampleMaterial({ kind, name: kind === 'text' ? 'legacy.txt' : 'broken.docx', bytes });
  const native = fakeNativeDesk([material]), api = native.api('failed-editor'); window.nekoCanvasDesk = api;
  if (kind === 'word') vi.mocked(mountWord).mockRejectedValue(Error('asset failed'));
  const exportCopy = vi.fn(async () => ({ status: 'cancelled' as const }));
  window.nekoCanvasFiles = { open: vi.fn(), exportCopy };
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(within(view.container).getByRole('status').textContent).toContain('could not be opened'));
  fireEvent.click(within(view.container).getByRole('button', { name: 'Export copy…' }));
  await waitFor(() => expect(exportCopy).toHaveBeenCalledOnce());
  expect(exportCopy).toHaveBeenCalledWith(expect.objectContaining({ name: material.name, bytes: new Uint8Array(bytes) }));
  expect(api.claim).not.toHaveBeenCalled(); expect(native.state().materials[0].bytes).toEqual(bytes); view.unmount();
});

it('clears the text editor failure only after the same material successfully retries loading', async () => {
  window.nekoCanvasDesk = fakeNativeDesk().api('text-retry');
  vi.mocked(loadCodeEditor).mockRejectedValueOnce(Error('script failed'));
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(within(view.container).getByRole('status').textContent).toContain('could not be opened'));
  fireEvent.click(within(view.container).getByRole('button', { name: 'Retry' }));
  await readyCode(view.container);
  await waitFor(() => expect(within(view.container).queryByRole('button', { name: 'Retry' })).toBeNull());
  expect(within(view.container).getByRole('status').textContent).not.toContain('could not be opened'); view.unmount();
});

it.each([[false, false], [false, true], [true, false], [true, true]])('clears a failed claim after retry, preserving newer status (%s), across hidden gates (%s)', async (newerStatus, hide) => {
  const reading: WordViewState = { version: 1, zoom: 1, page: 1, scroll: { top: 0, left: 0 }, selection: { from: 20, to: 20 }, undoTransfer: false };
  const native = fakeNativeDesk([sampleMaterial({ name: 'restore.docx', kind: 'word', editorState: reading })]);
  window.nekoCanvasDesk = native.api('restore'); const session = wordSession();
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 500, height: 300 }], { x: 0, y: 0, width: 500, height: 300 }); return session;
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(session.restoreSession).toHaveBeenCalled());
  vi.mocked(session.restoreSession).mockRejectedValueOnce(Error('restore failed'));
  const gate = view.container.querySelector('.nk-canvas-edit-gate')!;
  fireEvent.keyDown(gate, { key: 'Enter' });
  await waitFor(() => expect(within(view.container).getByRole('status').textContent).toContain('could not be retained'));
  expect(view.container.querySelector('.nk-canvas-edit-gate')).not.toBeNull();
  expect(view.container.querySelector('iframe')!.style.pointerEvents).toBe('none');
  if (hide) {
    view.rerender(<CanvasSurface state={{ ...state(), active: false }} />);
    expect(view.container.querySelector('.nk-canvas-edit-gate')).toBeNull();
    view.rerender(<CanvasSurface state={state()} />);
  }
  if (newerStatus) await act(async () => { vi.mocked(mountWord).mock.calls[0][3].onSave('save'); });
  fireEvent.keyDown(view.container.querySelector('.nk-canvas-edit-gate')!, { key: 'Enter' });
  await waitFor(() => expect(view.container.querySelector('.nk-canvas-edit-gate')).toBeNull());
  expect(within(view.container).getByRole('status').textContent).not.toContain('could not be retained');
  if (newerStatus) expect(within(view.container).getByRole('status').textContent).toContain('Use Export copy');
  expect(session.focus).toHaveBeenCalledOnce(); expect(native.state().materials[0].contentRevision).toBe(0); view.unmount();
});

it('clears an earlier queued activation failure when the already queued retry succeeds', async () => {
  const reading: WordViewState = { version: 1, zoom: 1, page: 1, scroll: { top: 0, left: 0 }, selection: { from: 1, to: 1 }, undoTransfer: false };
  const native = fakeNativeDesk([sampleMaterial({ name: 'queued.docx', kind: 'word', editorState: reading })]);
  window.nekoCanvasDesk = native.api('queued'); const session = wordSession();
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 500, height: 300 }], { x: 0, y: 0, width: 500, height: 300 }); return session;
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(session.getSession).toHaveBeenCalled());
  let reject!: (error: Error) => void;
  vi.mocked(session.restoreSession).mockImplementationOnce(() => new Promise<void>((_resolve, fail) => { reject = fail; }));
  const gate = view.container.querySelector('.nk-canvas-edit-gate')!;
  fireEvent.keyDown(gate, { key: 'Enter' }); fireEvent.keyDown(gate, { key: 'Enter' });
  await waitFor(() => expect(reject).toBeTypeOf('function'));
  await act(async () => { reject(Error('restore failed')); });
  await waitFor(() => expect(view.container.querySelector('.nk-canvas-edit-gate')).toBeNull());
  expect(within(view.container).getByRole('status').textContent).not.toContain('could not be retained');
  expect(session.focus).toHaveBeenCalledOnce(); view.unmount();
});

it('keeps a claimed replacement Word frame gated until restoration finishes and it is activated', async () => {
  const reading: WordViewState = { version: 1, zoom: 1, page: 1, scroll: { top: 0, left: 0 }, selection: { from: 1, to: 1 }, undoTransfer: false };
  const native = fakeNativeDesk([sampleMaterial({ name: 'claimed.docx', kind: 'word', editorState: reading })]);
  window.nekoCanvasDesk = native.api('claimed'); const first = wordSession(), replacement = wordSession();
  let restore!: () => void;
  vi.mocked(replacement.restoreSession).mockImplementationOnce(() => new Promise<void>(resolve => { restore = resolve; }));
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 500, height: 300 }], { x: 0, y: 0, width: 500, height: 300 });
    return vi.mocked(mountWord).mock.calls.length === 1 ? first : replacement;
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(first.getSession).toHaveBeenCalled()); await claim(view.container);
  expect(view.container.querySelector('iframe')!.style.pointerEvents).toBe('auto');
  await act(async () => { vi.mocked(mountWord).mock.calls[0][3].onError(Object.assign(Error('frame failed'), { fatal: true })); });
  fireEvent.click(await within(view.container).findByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(restore).toBeTypeOf('function'));
  expect(view.container.querySelector('iframe')!.style.pointerEvents).toBe('none');
  expect(view.container.querySelector('iframe')!.tabIndex).toBe(-1);
  expect(view.container.querySelector('.nk-canvas-edit-gate')).not.toBeNull();
  fireEvent.keyDown(view.container.querySelector('.nk-canvas-edit-gate')!, { key: 'Enter' });
  expect(replacement.focus).not.toHaveBeenCalled();
  await act(async () => { restore(); });
  await waitFor(() => expect(view.container.querySelector('.nk-canvas-edit-gate')).toBeNull());
  expect(replacement.focus).toHaveBeenCalledOnce();
  expect(view.container.querySelector('iframe')!.style.pointerEvents).toBe('auto');
  expect(native.state().materials).toHaveLength(1); expect(native.state().materials[0].bytes).toEqual(textBytes('original'));
  view.unmount();
});

it('projects one native material into both displays and carries the same latest draft through editing ownership', async () => {
  const native = fakeNativeDesk();
  window.nekoCanvasDesk = native.api('left'); const left = render(<CanvasSurface state={state()} />);
  const a = await readyCode(left.container);
  window.nekoCanvasDesk = native.api('right'); const right = render(<CanvasSurface state={state(1000)} />);
  const b = await readyCode(right.container);
  expect(within(left.container).getByTestId('material-position').dataset.id).toBe(within(right.container).getByTestId('material-position').dataset.id);
  expect(within(left.container).getByTestId('material-position').dataset.position).toBe('80,72');
  expect(within(right.container).getByTestId('material-position').dataset.position).toBe('-920,72');
  await claim(left.container);
  a.querySelector('textarea')!.value = 'unsaved current draft'; fireEvent.input(a);
  await waitFor(() => expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('unsaved current draft'));
  fireEvent.click(within(left.container).getByTestId('drag-across-display'));
  await waitFor(() => expect(within(right.container).getByTestId('material-position').dataset.position).toBe('100,72'));
  await claim(right.container);
  expect(b.value).toBe('unsaved current draft');
  expect(a).toBe(left.container.querySelector('neko-inline-code')); // existing editor survives layout and owner change
  expect(native.state().materials).toHaveLength(1); expect(native.state().materials[0].dirty).toBe(true);
});

it('reads the retained current draft from native state after a Surface remount', async () => {
  const native = fakeNativeDesk(); window.nekoCanvasDesk = native.api('first');
  const first = render(<CanvasSurface state={state()} />), editor = await readyCode(first.container);
  await claim(first.container); editor.querySelector('textarea')!.value = 'recover this'; fireEvent.input(editor);
  await waitFor(() => expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('recover this'));
  first.unmount(); window.nekoCanvasDesk = native.api('reloaded');
  const second = render(<CanvasSurface state={state()} />), restored = await readyCode(second.container);
  await waitFor(() => expect(restored.value).toBe('recover this'));
  expect(second.getByTestId('material-position').dataset.id).toBe('one-material');
  expect(second.container.textContent).toContain('note.txt •');
});

it.each([
  [{ shiftKey: true }, ['shift']], [{ ctrlKey: true }, ['control']],
  [{ altKey: true }, ['alt']], [{ metaKey: true }, ['meta']], [{}, []],
] as const)('keeps pointer-down modifiers through the first cross-view selection gesture: %j', async (keys, modifiers) => {
  const native = fakeNativeDesk(), old = native.api('old'), destination = native.api('destination');
  await old.claim('one-material'); window.nekoCanvasDesk = destination;
  const view = render(<CanvasSurface state={state()} />); await readyCode(view.container);
  const gate = view.container.querySelector('.nk-canvas-edit-gate')!;
  fireEvent.pointerDown(gate, { button: 0, pointerId: 7, clientX: 110, clientY: 140, ...keys });
  fireEvent.pointerMove(gate, { button: 0, pointerId: 7, clientX: 160, clientY: 140 });
  fireEvent.pointerUp(gate, { button: 0, pointerId: 7, clientX: 190, clientY: 140 });
  await waitFor(() => expect(destination.replayGesture).toHaveBeenCalledExactlyOnceWith('one-material', {
    points: [{ x: 110, y: 140 }, { x: 160, y: 140 }, { x: 190, y: 140 }], button: 'left', modifiers, clickCount: 1,
  }));
  expect(native.state().materials[0].editingOwner).toBe('destination');
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original');
});

it('exports retained current bytes with BOM/CRLF and cancellation leaves the dirty material intact', async () => {
  const bytes = new Uint8Array([0xef, 0xbb, 0xbf, ...new TextEncoder().encode('original\r\nline')]);
  const native = fakeNativeDesk([sampleMaterial({ bytes: bytes.buffer })]); window.nekoCanvasDesk = native.api('writer');
  const save = vi.fn(async () => ({ status: 'cancelled' as const }));
  window.nekoCanvasFiles = { open: async () => ({ status: 'cancelled' }), exportCopy: save };
  const view = render(<CanvasSurface state={state()} />), editor = await readyCode(view.container);
  await claim(view.container); editor.querySelector('textarea')!.value = 'after\nnext'; fireEvent.input(editor);
  fireEvent.click(within(view.container).getByRole('button', { name: 'Export copy…' }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  const payload = save.mock.calls[0] as unknown as [{ id: string; bytes: ArrayBuffer }];
  expect(payload[0].id).toBe('one-material');
  expect([...new Uint8Array(payload[0].bytes)]).toEqual([0xef, 0xbb, 0xbf, ...new TextEncoder().encode('after\r\nnext')]);
  expect(native.state().materials[0].dirty).toBe(true);
  expect(view.container.textContent).toContain('note.txt •');
});

it('uses the resident plus for native opening and file drop without an exit switch or duplicate local material', async () => {
  const native = fakeNativeDesk([]), api = native.api('right'); window.nekoCanvasDesk = api;
  const open = vi.fn(async () => { await api.create({ name: 'opened.txt', bytes: new Uint8Array(textBytes('opened')) }, { point: { x: 1080, y: 72 } });
    return { status: 'success' as const, id: 'created-1', name: 'opened.txt', bytes: textBytes('opened') }; });
  const importFiles = vi.fn(async () => { native.add(sampleMaterial({ id: 'dropped', name: 'dropped.txt' })); return { status: 'success' as const }; });
  window.nekoCanvasFiles = { open, importFiles, exportCopy: async () => ({ status: 'cancelled' }) };
  const setActive = vi.fn(); window.nekoCanvasHost = { getState: async () => state(), subscribe: () => () => {}, setActive };
  const view = render(<CanvasSurface showAdd state={state(1000)} />), plus = within(view.container).getByRole('button', { name: 'Add material' });
  await waitFor(() => expect(plus).not.toBeDisabled()); fireEvent.click(plus);
  await waitFor(() => expect(native.state().materials).toHaveLength(1));
  expect(open).toHaveBeenCalledWith({ point: { x: 1080, y: 72 } });
  expect(view.queryByRole('button', { name: 'Leave canvas' })).toBeNull(); expect(setActive).not.toHaveBeenCalled();
  const file = new File(['drop'], 'dropped.txt', { type: 'text/plain' });
  await waitFor(() => expect(plus).not.toBeDisabled());
  fireEvent.dragOver(plus, { dataTransfer: { types: ['Files'], dropEffect: '' } });
  fireEvent.drop(plus, { dataTransfer: { types: ['Files'], files: [file] } });
  await waitFor(() => expect(importFiles).toHaveBeenCalledTimes(1));
  expect(importFiles.mock.calls[0]).toEqual([[file], { point: { x: 1080, y: 72 } }]);
  expect(native.state().materials).toHaveLength(2);
});

function wordSession(): WordSession {
  const session = { version: 1 as const, zoom: 1, page: 1, scroll: { top: 0, left: 0 }, selection: null, undoTransfer: false as const };
  return { ready: Promise.resolve(), fit: vi.fn(async () => {}), focus: vi.fn(async () => {}), destroy: vi.fn(),
    getSession: vi.fn(async () => session), restoreSession: vi.fn(async () => {}),
    checkpoint: vi.fn(async () => ({ bytes: new Uint8Array([1, 2]), session, revision: 0 })), exportDocx: vi.fn(async () => new Blob()) };
}
it('initializes Word once per content revision and keeps New separate from the open material', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'old.docx', kind: 'word' })]); window.nekoCanvasDesk = native.api('word');
  vi.mocked(mountWord).mockImplementation(async () => wordSession());
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(vi.mocked(mountWord)).toHaveBeenCalled());
  await act(async () => {});
  expect(vi.mocked(mountWord)).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.mocked(mountWord).mock.calls[0][3].onNew?.({ name: 'new.docx', mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', bytes: new Uint8Array([4, 5]) }); });
  await waitFor(() => expect(native.state().materials).toHaveLength(2));
  expect(native.state().materials[0].id).toBe('one-material');
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original');
  view.unmount();
});

it.each([[1, true], [3, false]] as const)('restores the Word caret before first body replay (clicks %i, Shift %s)', async (clickCount, shiftKey) => {
  const retained = { version: 1 as const, zoom: .79, page: 1, scroll: { top: 0, left: 0 }, selection: { from: 48, to: 48 }, undoTransfer: false as const };
  const native = fakeNativeDesk([sampleMaterial({ name: 'test-only.docx', kind: 'word', editorState: retained })]);
  const old = native.api('old'), destination = native.api('word-destination'); await old.claim('one-material');
  window.nekoCanvasDesk = destination;
  const session = wordSession(); vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 500, height: 300 }], { x: 0, y: 0, width: 500, height: 300 }); return session;
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(session.restoreSession).toHaveBeenCalledWith(retained));
  expect(vi.mocked(session.restoreSession).mock.calls.some(call => call[1]?.focus === true)).toBe(false);
  const gate = view.container.querySelector('.nk-canvas-edit-gate')!;
  fireEvent.pointerDown(gate, { button: 0, pointerId: 1, clientX: 150, clientY: 150, shiftKey });
  fireEvent.mouseDown(gate, { detail: clickCount, shiftKey });
  fireEvent.pointerUp(gate, { button: 0, pointerId: 1, clientX: 150, clientY: 150, shiftKey });
  await waitFor(() => expect(destination.replayGesture).toHaveBeenCalledOnce());
  expect(destination.replayGesture).toHaveBeenCalledWith('one-material', expect.objectContaining({ clickCount, modifiers: shiftKey ? ['shift'] : [], frame: true }));
  expect(session.restoreSession).toHaveBeenLastCalledWith(retained);
  expect(session.focus).toHaveBeenCalledOnce();
  const restoreOrder = vi.mocked(session.restoreSession).mock.invocationCallOrder.slice(-1)[0];
  const focusOrder = vi.mocked(session.focus).mock.invocationCallOrder[0];
  expect(restoreOrder).toBeLessThan(focusOrder);
  expect(focusOrder).toBeLessThan(vi.mocked(destination.replayGesture!).mock.invocationCallOrder[0]);
  expect(vi.mocked(mountWord)).toHaveBeenCalledTimes(1);
});

it.each([false, true])('clears only the failed layout message on pointerup retry (later message: %s)', async later => {
  const native = fakeNativeDesk(), api = native.api('layout-retry'); window.nekoCanvasDesk = api;
  window.nekoCanvasFiles = { open: async () => ({ status: 'cancelled' }), exportCopy: vi.fn() };
  vi.mocked(api.updateLayout).mockResolvedValueOnce({ status: 'failed', error: 'write_failed' });
  const view = render(<CanvasSurface showAdd state={state()} />); await readyCode(view.container);
  const start = native.state().materials[0].width;
  const pointer = { button: 0, pointerId: 2, clientY: 100 };
  fireEvent.pointerDown(view.container.querySelector('.nk-canvas-resize-e')!, { ...pointer, clientX: 100 });
  fireEvent.pointerMove(window, { ...pointer, buttons: 1, clientX: 140 });
  await waitFor(() => expect(view.getByRole('status')).toHaveTextContent('could not be retained'));
  expect(native.state().materials[0].width).toBe(start);
  if (later) await act(async () => { fireEvent.click(view.getByRole('button', { name: 'Add material' })); });
  await act(async () => { fireEvent.pointerUp(window, { ...pointer, clientX: 150 }); });
  expect(api.updateLayout).toHaveBeenCalledTimes(2);
  expect(native.state().materials[0].width).toBe(start + 50);
  expect(view.getByRole('status').textContent).toBe(later ? 'Cancelled' : '');
  view.unmount();
});

it('commits the resize pointerup endpoint when the final move was coalesced', async () => {
  const material = sampleMaterial({ width: 895.60546875, height: 680 }), expectedWidth = material.width + 50;
  const native = fakeNativeDesk([material]), api = native.api('resize'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />); await readyCode(view.container);
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 100, clientY: 100 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 147.6, clientY: 100 });
  fireEvent.pointerUp(window, { pointerId: 2, clientX: 150, clientY: 100 });
  await waitFor(() => expect(native.state().materials[0].width).toBeCloseTo(expectedWidth));
  expect(native.state().materials[0].position).toEqual(material.position);
  expect(api.updateLayout).toHaveBeenCalledOnce();
});

it.each(['text', 'word'] as const)('settles the %s resize mouse release when lost capture precedes its final move and up', async kind => {
  const material = sampleMaterial({ kind, width: 895.60546875, height: 680 }), expectedWidth = material.width + 50;
  const native = fakeNativeDesk([material]), api = native.api('resize'); window.nekoCanvasDesk = api;
  vi.mocked(mountWord).mockResolvedValue(wordSession());
  const view = render(<CanvasSurface state={state()} />);
  if (kind === 'text') await readyCode(view.container); else await waitFor(() => expect(mountWord).toHaveBeenCalledOnce());
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, buttons: 1, pointerId: 2, pointerType: 'mouse', clientX: 100, clientY: 100 });
  fireEvent.pointerMove(window, { buttons: 1, pointerId: 2, pointerType: 'mouse', clientX: 147.6, clientY: 100 });
  fireEvent(handle, new PointerEvent('lostpointercapture', { bubbles: true, button: -1, buttons: 0,
    pointerId: 2, pointerType: 'mouse', clientX: 150, clientY: 100 }));
  fireEvent.pointerMove(window, { button: -1, buttons: 0, pointerId: 2, pointerType: 'mouse', clientX: 150, clientY: 100 });
  fireEvent.pointerUp(window, { button: 0, buttons: 0, pointerId: 2, pointerType: 'mouse', clientX: 150, clientY: 100 });
  await waitFor(() => expect(native.state().materials[0].width).toBeCloseTo(expectedWidth));
  expect(api.updateLayout).toHaveBeenCalledOnce();
  expect(native.state().materials[0]).toMatchObject({ position: { x: 80, y: 72 }, height: 680, contentRevision: 0, dirty: false });
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original');
});

it.each(['n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw'])('uses the final pointerup point for the common Word %s handle and preserves its opposite edges', async edge => {
  const material = sampleMaterial({ kind: 'word', name: 'TEST-ONLY.docx', width: 650, height: 680 });
  const native = fakeNativeDesk([material]), api = native.api('resize'); window.nekoCanvasDesk = api;
  vi.mocked(mountWord).mockResolvedValue(wordSession());
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(mountWord).toHaveBeenCalledOnce());
  const handle = view.container.querySelector('.nk-canvas-resize-' + edge)!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 100, clientY: 100 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 147.6, clientY: 147.6 });
  fireEvent.pointerUp(window, { pointerId: 2, clientX: 150, clientY: 150 });
  const width = 650 + (edge.includes('w') ? -50 : edge.includes('e') ? 50 : 0);
  const height = 680 + (edge.includes('n') ? -50 : edge.includes('s') ? 50 : 0);
  await waitFor(() => expect(native.state().materials[0]).toMatchObject({ width, height,
    position: { x: 80 + (edge.includes('w') ? 50 : 0), y: 72 + (edge.includes('n') ? 50 : 0) } }));
  expect(api.updateLayout).toHaveBeenCalledOnce();
  expect(native.state().materials[0]).toMatchObject({ contentRevision: 0, dirty: false });
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original');
});

it('uses the image pointerup endpoint proportionally while preserving the opposite corner', async () => {
  const native = fakeNativeDesk([picture({ width: 520, height: 296, layoutRevision: 1 })]), api = native.api('image');
  window.nekoCanvasDesk = api; const view = render(<CanvasSurface state={state()} />);
  const image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(image); }); expect(api.updateLayout).not.toHaveBeenCalled();
  const handle = view.container.querySelector('.nk-canvas-resize-nw')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 600, clientY: 250 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 552.4, clientY: 226.2 });
  fireEvent(handle, new PointerEvent('lostpointercapture', { bubbles: true, pointerType: 'mouse', pointerId: 2,
    button: -1, buttons: 0, clientX: 550, clientY: 225 }));
  fireEvent.pointerUp(window, { pointerId: 2, clientX: 550, clientY: 225 });
  await waitFor(() => expect(native.state().materials[0]).toMatchObject({ width: 570, height: 321, position: { x: 30, y: 47 } }));
  const current = native.state().materials[0]; expect(current.width / (current.height - 36)).toBe(2);
  expect(current.position.x + current.width).toBe(600); expect(current.position.y + current.height).toBe(368);
  expect(api.updateLayout).toHaveBeenCalledOnce(); expect(current).toMatchObject({ contentRevision: 0, dirty: false });
  expect(new TextDecoder().decode(current.bytes)).toBe('original');
});

it.each(['pointercancel', 'lostpointercapture', 'blur'])('releases resize on %s without applying its coordinates', async type => {
  const native = fakeNativeDesk(), api = native.api('resize'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />); await readyCode(view.container);
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 100, clientY: 100 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 147.6, clientY: 100 });
  if (type === 'blur') fireEvent(window, new MouseEvent(type, { clientX: 200, clientY: 200 }));
  else fireEvent(handle, new PointerEvent(type, { bubbles: true, pointerId: 2, pointerType: 'mouse',
    buttons: type === 'lostpointercapture' ? 1 : 0, clientX: 200, clientY: 200 }));
  await waitFor(() => expect(native.state().materials[0].width).toBeCloseTo(567.6));
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 250, clientY: 100 });
  fireEvent.pointerUp(window, { pointerId: 2, clientX: 250, clientY: 100 });
  await act(async () => {}); expect(native.state().materials[0].width).toBeCloseTo(567.6);
  expect(api.updateLayout).toHaveBeenCalledOnce();
});

it.each(['touch', 'pen', 'other-target', 'detached-target'])('does not settle a lost capture endpoint for %s', async reason => {
  const native = fakeNativeDesk(), api = native.api('resize'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />); await readyCode(view.container);
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 100, clientY: 100 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 147.6, clientY: 100 });
  // Removing during capture retains the real event path while its registered target becomes disconnected.
  if (reason === 'detached-target') window.addEventListener('lostpointercapture', () => handle.remove(), { capture: true, once: true });
  const target = reason === 'other-target' ? view.container.querySelector('.nk-canvas-resize-w')! : handle;
  fireEvent(target, new PointerEvent('lostpointercapture', { bubbles: true, pointerId: 2,
    pointerType: reason === 'touch' || reason === 'pen' ? reason : 'mouse', buttons: 0, clientX: 200, clientY: 100 }));
  fireEvent.pointerUp(window, { pointerId: 2, clientX: 250, clientY: 100 });
  await waitFor(() => expect(native.state().materials[0].width).toBeCloseTo(567.6));
  expect(api.updateLayout).toHaveBeenCalledOnce();
});

it.each(['pointerup', 'pointercancel', 'lostpointercapture'])('ignores another pointer %s while the resize pointer remains active', async type => {
  const native = fakeNativeDesk(), api = native.api('resize'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />); await readyCode(view.container);
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 100, clientY: 100 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 147.6, clientY: 100 });
  fireEvent(window, new PointerEvent(type, { pointerId: 3, clientX: 300, clientY: 100 }));
  fireEvent.pointerUp(window, { pointerId: 2, clientX: 150, clientY: 100 });
  await waitFor(() => expect(native.state().materials[0].width).toBe(570));
  expect(api.updateLayout).toHaveBeenCalledOnce();
});

it.each([true, false])('ends a chorded resize at the primary button release (left first: %s)', async leftFirst => {
  const native = fakeNativeDesk(), api = native.api('resize'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />); await readyCode(view.container);
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  const pointer = { pointerId: 2, pointerType: 'mouse', clientY: 100 };
  fireEvent.pointerDown(handle, { ...pointer, button: 0, buttons: 1, clientX: 100 });
  fireEvent.pointerMove(window, { ...pointer, button: 2, buttons: 3, clientX: 147.6 });
  if (leftFirst) {
    fireEvent.pointerMove(window, { ...pointer, button: 0, buttons: 2, clientX: 150 });
    fireEvent.pointerMove(window, { ...pointer, button: -1, buttons: 2, clientX: 250 });
    fireEvent.pointerUp(window, { ...pointer, button: 2, buttons: 0, clientX: 300 });
  } else {
    fireEvent.pointerMove(window, { ...pointer, button: 2, buttons: 1, clientX: 147.6 });
    fireEvent.pointerUp(window, { ...pointer, button: 0, buttons: 0, clientX: 150 });
  }
  await waitFor(() => expect(native.state().materials[0].width).toBe(570));
  expect(api.updateLayout).toHaveBeenCalledOnce();
});

it('still checkpoints reading state on a pointerup outside any resize gesture', async () => {
  const native = fakeNativeDesk(), api = native.api('reading'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />), editor = await readyCode(view.container); await claim(view.container);
  vi.mocked(api.updateContent).mockClear();
  fireEvent(editor, new Event('sessionchange'));
  fireEvent.pointerUp(window, { pointerId: 3, clientX: 150, clientY: 100 });
  await act(async () => {}); expect(api.updateReadingState).toHaveBeenCalledOnce();
  expect(api.updateContent).not.toHaveBeenCalled();
  expect(native.state().materials[0]).toMatchObject({ dirty: false, contentRevision: 0 });
});

it('keeps ultra-wide image resizing proportional without applying a text editor minimum height', async () => {
  const material: CanvasMaterial = sampleMaterial({ kind: 'image', name: 'wide.png', mime: 'image/png', width: 680, height: 57.25, layoutRevision: 1 });
  const native = fakeNativeDesk([material]); window.nekoCanvasDesk = native.api('image');
  const view = render(<CanvasSurface state={state()} />);
  const image = await within(view.container).findByRole('img', { name: 'wide.png' });
  Object.defineProperties(image, { complete: { value: true }, naturalWidth: { value: 4096 }, naturalHeight: { value: 128 } });
  await act(async () => { fireEvent.load(image); });
  const handle = view.container.querySelector('.nk-canvas-resize-s')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 100, clientY: 100 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 100, clientY: 101 }); fireEvent.pointerUp(window, { pointerId: 2, clientX: 100, clientY: 101 });
  await waitFor(() => expect(native.state().materials[0].width).toBeCloseTo(712));
  const current = native.state().materials[0]; expect(current.width / (current.height - 36)).toBeCloseTo(32);
});

it('offers a real retry after a Word mount failure and retains the same native material', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'old.docx', kind: 'word' })]); window.nekoCanvasDesk = native.api('word');
  vi.mocked(mountWord).mockRejectedValueOnce(Error('initialization failed')).mockResolvedValue(wordSession());
  const view = render(<CanvasSurface state={state()} />);
  const retry = await within(view.container).findByRole('button', { name: 'Retry' });
  fireEvent.click(retry);
  await waitFor(() => expect(vi.mocked(mountWord)).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(within(view.container).queryByRole('button', { name: 'Retry' })).toBeNull());
  expect(native.state().materials).toHaveLength(1);
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original');
});

it.each(['navigation', 'frame-error'])('reopens the retained Word draft after a ready session has a fatal %s', async reason => {
  const reading: WordViewState = { version: 1, zoom: .52, page: 3, scroll: { top: 400, left: 0 },
    selection: { from: 48, to: 64 }, undoTransfer: false, viewportWidth: 509.4336 };
  const material = sampleMaterial({ name: 'TEST-ONLY.docx', kind: 'word', bytes: textBytes('retained current draft'),
    dirty: true, contentRevision: 4, layoutRevision: 7, editorState: reading });
  const native = fakeNativeDesk([material]), api = native.api('word'); window.nekoCanvasDesk = api;
  const first = wordSession(), replacement = wordSession();
  vi.mocked(mountWord).mockResolvedValueOnce(first).mockResolvedValue(replacement);
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(first.getSession).toHaveBeenCalled()); await act(async () => {});
  const retained = native.state().materials[0];
  await act(async () => {
    const callbacks = vi.mocked(mountWord).mock.calls[0][3];
    callbacks.onGesture(false); callbacks.onRegions([]);
    callbacks.onError(Object.assign(Error(reason), { fatal: true }));
    if (reason === 'frame-error') callbacks.onSave('save');
  });
  fireEvent.click(await within(view.container).findByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(mountWord).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(replacement.getSession).toHaveBeenCalled());
  expect(first.destroy).toHaveBeenCalledOnce();
  expect(vi.mocked(mountWord).mock.calls[1][1]).toEqual(new Uint8Array(material.bytes));
  expect(replacement.restoreSession).toHaveBeenCalledWith(reading);
  expect(within(view.container).queryByRole('button', { name: 'Retry' })).toBeNull();
  expect(within(view.container).getByRole('status').textContent).not.toContain('could not be opened');
  if (reason === 'frame-error') expect(within(view.container).getByRole('status').textContent).toContain('Use Export copy');
  expect(native.state().materials[0]).toEqual(retained);
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('retained current draft');
  expect(api.updateContent).not.toHaveBeenCalled(); expect(api.updateLayout).not.toHaveBeenCalled();
  view.unmount();
});

it('offers code loading retry and restores retained content without duplicating the material', async () => {
  const native = fakeNativeDesk(); window.nekoCanvasDesk = native.api('code');
  vi.mocked(loadCodeEditor).mockRejectedValueOnce(Error('asset failed'));
  const view = render(<CanvasSurface state={state()} />);
  fireEvent.click(await within(view.container).findByRole('button', { name: 'Retry' }));
  const editor = await readyCode(view.container);
  await waitFor(() => expect(editor.value).toBe('original'));
  expect(native.state().materials).toHaveLength(1);
});

it('keeps restored Word zoom and reading position when hidden and shown, and avoids reloading identical bytes', async () => {
  const saved = { version: 1 as const, zoom: 0.35, page: 3, scroll: { top: 400, left: 0 }, selection: { from: 5, to: 7 }, undoTransfer: false as const };
  const material = sampleMaterial({ name: 'old.docx', kind: 'word', editorState: saved });
  const native = fakeNativeDesk([material]), api = native.api('word'); window.nekoCanvasDesk = api;
  const session = wordSession(); vi.mocked(mountWord).mockResolvedValue(session);
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(session.restoreSession).toHaveBeenCalledWith(saved));
  view.rerender(<CanvasSurface state={{ ...state(), active: false }} />);
  view.rerender(<CanvasSurface state={state()} />);
  expect(session.fit).not.toHaveBeenCalled();
  const remote = native.api('remote');
  await act(async () => {
    const owner = await remote.claim(material.id);
    if (owner.status !== 'success') throw Error('fixture claim');
    await remote.updateContent(material.id, { claimId: owner.claimId, baseRevision: 0,
      bytes: new Uint8Array(material.bytes), dirty: false, editorState: { ...saved, page: 4 } });
  });
  await waitFor(() => expect(session.restoreSession).toHaveBeenCalledWith(expect.objectContaining({ page: 4 })));
  expect(vi.mocked(mountWord)).toHaveBeenCalledTimes(1);
  const replacement = wordSession(); vi.mocked(mountWord).mockResolvedValueOnce(replacement);
  await act(async () => {
    const owner = await remote.claim(material.id);
    if (owner.status !== 'success') throw Error('fixture claim');
    await remote.updateContent(material.id, { claimId: owner.claimId, baseRevision: 1,
      bytes: new Uint8Array([9]), dirty: true, editorState: { ...saved, page: 5 } });
  });
  await waitFor(() => expect(replacement.restoreSession).toHaveBeenCalledExactlyOnceWith({ ...saved, page: 5 }));
  view.unmount();
});

it('initial image fit uses the remaining visible area and does not clamp an existing user position', async () => {
  const material = sampleMaterial({ kind: 'image', name: 'initial.png', mime: 'image/png', position: { x: 80, y: 72 }, layoutRevision: 0 });
  const native = fakeNativeDesk([material]); window.nekoCanvasDesk = native.api('image');
  const view = render(<CanvasSurface state={{ ...state(), bounds: { x: 0, y: 0, width: 640, height: 500 } }} />);
  const image = await within(view.container).findByRole('img', { name: 'initial.png' });
  Object.defineProperties(image, { complete: { value: true }, naturalWidth: { value: 2000 }, naturalHeight: { value: 1000 } });
  fireEvent.load(image);
  await waitFor(() => expect(native.state().materials[0].layoutRevision).toBe(1));
  const fitted = native.state().materials[0];
  expect(fitted.position).toEqual({ x: 80, y: 72 });
  expect(fitted.position.x + fitted.width).toBeLessThanOrEqual(640 - 24);
  expect(fitted.position.y + fitted.height).toBeLessThanOrEqual(500 - 24);
  expect(fitted.width / (fitted.height - 36)).toBeCloseTo(2);
});

it.each([1, 2, 250])('projects Word from one logical viewport during %ipx width steps without queuing editor RPC', async step => {
  const saved: WordViewState = { version: 1, zoom: .79, page: 2, scroll: { top: 30, left: 0 }, selection: { from: 5, to: 7 }, undoTransfer: false };
  const native = fakeNativeDesk([sampleMaterial({ name: 'test.docx', kind: 'word', width: 650, height: 680, editorState: saved })]);
  const api = native.api('word'); window.nekoCanvasDesk = api;
  const session = wordSession(), column = { x: 0, y: 0, width: 644, height: 2500 };
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([column], column); return session;
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(session.restoreSession).toHaveBeenCalledWith(saved));
  await act(async () => {}); const restores = vi.mocked(session.restoreSession).mock.calls.length, reads = vi.mocked(session.getSession).mock.calls.length;
  const resize = async (width: number, height = 680) => { await act(async () => {
    await api.updateLayout('one-material', { width, height, baseRevision: native.state().materials[0].layoutRevision });
  }); };
  for (let next = 650 + step; next <= 900; next += step) await resize(next);
  const frame = view.container.querySelector('iframe')!;
  expect(frame.style.width).toBe('644px'); expect(frame.style.transform).toBe(`scale(${900 / 644})`);
  expect(view.container.querySelector('header')!.style.width).toBe('');
  expect(view.getByTestId('material-position').style.width).toBe('900px');
  expect(frame.style.clipPath).toContain(`M0 0h644v${644 / (900 / 644)}`);
  expect(session.getSession).toHaveBeenCalledTimes(reads); expect(session.restoreSession).toHaveBeenCalledTimes(restores);
  await resize(900, 1000); expect(parseFloat(frame.style.height)).toBeCloseTo(964 / (900 / 644));
  for (let next = 900 - step; next >= 650; next -= step) await resize(next);
  expect(frame.style.transform).toBe(`scale(${650 / 644})`); expect(frame.style.width).toBe('644px');
  expect(session.restoreSession).toHaveBeenCalledTimes(restores); expect(mountWord).toHaveBeenCalledTimes(1);
  view.unmount();
});

it('removes keyboard focus from the Word frame when another view takes the claim', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'test.docx', kind: 'word', width: 650, height: 680 })]);
  window.nekoCanvasDesk = native.api('word');
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 644, height: 644 }], { x: 0, y: 0, width: 644, height: 2500 }); return wordSession();
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(mountWord).toHaveBeenCalledOnce());
  await claim(view.container);
  const frame = view.container.querySelector('iframe')!;
  frame.focus(); expect(document.activeElement).toBe(frame);
  await act(async () => { await native.api('other').claim('one-material'); });
  await waitFor(() => expect(frame.tabIndex).toBe(-1));
  expect(document.activeElement).not.toBe(frame); view.unmount();
});

it('does not reload acknowledged Word bytes over a failed checkpoint on retry or handoff', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'test.docx', kind: 'word' })]);
  const api = native.api('word'); window.nekoCanvasDesk = api;
  const session = wordSession(); vi.mocked(session.checkpoint).mockRejectedValue(Error('frame failed'));
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 500, height: 300 }], { x: 0, y: 0, width: 500, height: 300 });
    return session;
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(mountWord).toHaveBeenCalledOnce()); await claim(view.container);
  const callbacks = vi.mocked(mountWord).mock.calls[0][3];
  await act(async () => { callbacks.onChange(); });
  await act(async () => { callbacks.onError(Object.assign(Error('frame failed'), { fatal: true })); });
  await act(async () => { fireEvent.click(view.getByRole('button', { name: 'Retry' })); fireEvent.pointerUp(window); });
  await act(async () => { await expect(native.api('next').claim('one-material')).rejects.toThrow('editor-unavailable'); });
  expect(mountWord).toHaveBeenCalledOnce(); expect(api.updateContent).not.toHaveBeenCalled();
  expect(view.getByRole('status')).toHaveTextContent('could not be retained');
  view.unmount();
});

it('reloads the acknowledged Word document after a saved rescue copy instead of reusing the edited session', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'test.docx', kind: 'word', width: 650, height: 680 })]);
  const api = native.api('word'); window.nekoCanvasDesk = api;
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 644, height: 644 }], { x: 0, y: 0, width: 644, height: 2500 }); return wordSession();
  });
  const save = vi.fn(async () => ({ status: 'success' as const, id: 'one-material', name: 'rescued.docx', byteLength: 2 }));
  window.nekoCanvasFiles = { open: async () => ({ status: 'cancelled' }), exportCopy: save };
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(mountWord).toHaveBeenCalledOnce());
  await claim(view.container);
  const write = api.updateContent;
  api.updateContent = vi.fn(async () => ({ status: 'failed' as const, error: 'stale_claim' }));
  await act(async () => { vi.mocked(mountWord).mock.calls[0][3].onChange(); });
  await waitFor(() => expect(view.container.querySelector('.nk-canvas-edit-gate')).not.toBeNull());
  api.updateContent = write;
  fireEvent.click(within(view.container).getByRole('button', { name: 'Export copy…' }));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  // The desk still holds the original bytes, but the live session holds the rescued edit.
  await claim(view.container);
  await waitFor(() => expect(mountWord).toHaveBeenCalledTimes(2));
  expect([...vi.mocked(mountWord).mock.calls[1][1]]).toEqual([...new Uint8Array(native.state().materials[0].bytes)]);
  view.unmount();
});

it('retains the Word logical viewport with its current session and restores the same scaled view after remount', async () => {
  const saved: WordViewState = { version: 1, zoom: .79, page: 2, scroll: { top: 30, left: 0 }, selection: { from: 5, to: 7 }, undoTransfer: false, viewportWidth: 650 };
  const native = fakeNativeDesk([sampleMaterial({ name: 'test.docx', kind: 'word', width: 900, editorState: saved })]);
  const api = native.api('word'); window.nekoCanvasDesk = api;
  const current = { ...saved, page: 5, viewportWidth: undefined };
  const session = wordSession(); session.checkpoint = vi.fn(async () => ({ bytes: new Uint8Array([1, 2]), session: current, revision: 1 }));
  session.getSession = vi.fn(async () => current);
  let callbacks!: Parameters<typeof mountWord>[3];
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 3, y: 0, width: 644, height: 644 }], { x: 3, y: 0, width: 644, height: 2500 }); return session;
  });
  const save = vi.fn(async () => ({ status: 'cancelled' as const }));
  window.nekoCanvasFiles = { open: async () => ({ status: 'cancelled' }), exportCopy: save };
  const first = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(session.restoreSession).toHaveBeenCalledWith(saved));
  await claim(first.container);
  await act(async () => { vi.mocked(mountWord).mock.calls[0][3].onSessionChange?.(current); });
  await waitFor(() => expect(native.state().materials[0].editorState).toEqual({ ...current, viewportWidth: 650 }));
  expect(session.checkpoint).not.toHaveBeenCalled(); expect(api.updateContent).not.toHaveBeenCalled();
  fireEvent.click(within(first.container).getByRole('button', { name: 'Export copy…' }));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(native.state().materials[0].editorState).toEqual({ ...current, viewportWidth: 650 });
  expect(first.container.querySelector('iframe')!.style.transform).toBe(`scale(${900 / 644})`);
  first.unmount(); window.nekoCanvasDesk = native.api('reloaded');
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, listener) => { callbacks = listener; return wordSession(); });
  const second = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(mountWord).toHaveBeenCalledTimes(2));
  expect(second.container.querySelector('iframe')!.style.width).toBe('650px');
  expect(second.container.querySelector('iframe')!.style.transform).toBe(`scale(${900 / 650})`);
  await act(async () => { callbacks.onRegions([{ x: 3, y: 0, width: 644, height: 644 }], { x: 3, y: 0, width: 644, height: 2500 }); });
  expect(second.container.querySelector('iframe')!.style.width).toBe('644px');
  expect(second.container.querySelector('iframe')!.style.transform).toBe(`scale(${900 / 644})`);
  second.unmount();
});

it('fits a newly imported Word with only native viewport metadata instead of restoring an incomplete reading state', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'new.docx', kind: 'word', width: 900, editorState: { viewportWidth: 650 } })]);
  window.nekoCanvasDesk = native.api('word');
  const session = wordSession(); vi.mocked(mountWord).mockResolvedValue(session);
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(session.fit).toHaveBeenCalledWith('width'));
  expect(session.restoreSession).not.toHaveBeenCalled();
  expect(view.container.querySelector('iframe')!.style.width).toBe('650px');
  expect(view.container.querySelector('iframe')!.style.transform).toBe(`scale(${900 / 650})`);
  view.unmount();
});

it.each([0, -1, Infinity, NaN])('rejects invalid Word logical viewport %s without loading or changing retained bytes', async viewportWidth => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'test.docx', kind: 'word', editorState: { viewportWidth } })]);
  window.nekoCanvasDesk = native.api('word');
  const view = render(<CanvasSurface state={state()} />);
  await within(view.container).findByRole('button', { name: 'Retry' });
  expect(mountWord).not.toHaveBeenCalled();
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original'); view.unmount();
});

it('keeps header and handles on the shared frame and only reveals the complete normalized Word column', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'test.docx', kind: 'word', width: 650, height: 680 })]);
  window.nekoCanvasDesk = native.api('word'); let width = 650;
  const column = { x: 25, y: 0, width: 600, height: 500 }, control = { x: 500, y: 40, width: 20, height: 30 };
  let callbacks!: Parameters<typeof mountWord>[3];
  vi.mocked(mountWord).mockImplementation(async (frame, _bytes, _name, listener) => {
    Object.defineProperty(frame, 'clientWidth', { get: () => width }); callbacks = listener;
    listener.onRegions([column, control], column); return wordSession();
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(view.container.querySelector('iframe')?.style.width).toBe('600px'));
  const frame = view.container.querySelector('iframe')!;
  expect(frame.style.clipPath).toBe('inset(50%)'); // The old wider viewport must not masquerade as a complete paper.
  expect(view.container.querySelector('header')?.getAttribute('style')).toBeNull();
  const card = view.container.querySelector<HTMLElement>('.nk-canvas-material')!;
  expect(card.style.getPropertyValue('--nk-material-left')).toBe(''); expect(card.style.getPropertyValue('--nk-material-right')).toBe('');
  width = 600;
  await act(async () => { const full = { ...column, x: 0 }; callbacks.onRegions([full, control], full); });
  expect(frame.style.left).toBe('0px'); expect(frame.style.transform).toBe(`scale(${650 / 600})`);
  expect(frame.style.clipPath).toContain('M0 0h600v500'); expect(frame.style.clipPath).toContain('M500 40h20v30');
  expect(parseFloat(view.container.querySelector<HTMLElement>('.nk-canvas-edit-gate')!.style.width)).toBeCloseTo(650);
  // Every visible region still receives input, but the material is a single keyboard stop.
  expect([...view.container.querySelectorAll<HTMLElement>('.nk-canvas-edit-gate')].map(gate => gate.tabIndex)).toEqual([0, -1]);
  view.unmount();
});

it('clips the full document column to the current viewport height without changing shared handle bounds', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'test.docx', kind: 'word', width: 650, height: 680 })]);
  const api = native.api('word'); window.nekoCanvasDesk = api;
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 644, height: 644 }], { x: 0, y: -600, width: 644, height: 2500 }); return wordSession();
  });
  const view = render(<CanvasSurface state={state()} />), scale = 650 / 644;
  await waitFor(() => expect(view.container.querySelector('iframe')?.style.clipPath).toContain(`v${644 / scale}`));
  await act(async () => { await api.updateLayout('one-material', { height: 1000, baseRevision: native.state().materials[0].layoutRevision }); });
  expect(view.container.querySelector('iframe')?.style.clipPath).toContain(`M0 0h644v${964 / scale}`);
  expect(parseFloat(view.container.querySelector<HTMLElement>('.nk-canvas-edit-gate')!.style.height)).toBeCloseTo(964);
  expect(view.container.querySelector('header')?.style.width).toBe(''); view.unmount();
});

it('can export the live owner draft to a copy after Native workdesk writing fails', async () => {
  const native = fakeNativeDesk(), api = native.api('writer'); window.nekoCanvasDesk = api;
  api.updateContent = vi.fn().mockRejectedValue(Error('ENOSPC'));
  const save = vi.fn(async () => ({ status: 'success' as const, id: 'one-material', name: 'rescue.txt', byteLength: 14 }));
  window.nekoCanvasFiles = { open: async () => ({ status: 'cancelled' }), exportCopy: save };
  const view = render(<CanvasSurface state={state()} />), editor = await readyCode(view.container);
  await claim(view.container);
  editor.querySelector('textarea')!.value = 'current rescue'; fireEvent.input(editor);
  await waitFor(() => expect(api.updateContent).toHaveBeenCalled());
  await waitFor(() => expect(within(view.container).getByRole('status').textContent).toContain('could not be retained'));
  fireEvent.click(within(view.container).getByRole('button', { name: 'Export copy…' }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  const payload = save.mock.calls[0] as unknown as [{ id: string; bytes: Uint8Array }];
  expect(payload[0].id).toBe('one-material');
  expect(new TextDecoder().decode(payload[0].bytes)).toBe('current rescue');
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original');
  expect(view.container.textContent).toContain('note.txt •');
});

it('does not export old Native bytes when the current Word snapshot fails', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'draft.docx', kind: 'word' })]); window.nekoCanvasDesk = native.api('word');
  const session = wordSession(); vi.mocked(session.checkpoint).mockRejectedValue(Error('current snapshot unavailable'));
  vi.mocked(mountWord).mockResolvedValue(session);
  const save = vi.fn(async () => ({ status: 'cancelled' as const }));
  window.nekoCanvasFiles = { open: async () => ({ status: 'cancelled' }), exportCopy: save };
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(mountWord).toHaveBeenCalled());
  fireEvent.click(within(view.container).getByRole('button', { name: 'Export copy…' }));
  await waitFor(() => expect(within(view.container).getByRole('status').textContent).toContain('Saving failed'));
  expect(session.checkpoint).toHaveBeenCalled(); expect(save).not.toHaveBeenCalled();
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original');
});

function decoded(image: HTMLElement, width = 2000, height = 1000) {
  Object.defineProperties(image, { complete: { value: true, configurable: true },
    naturalWidth: { value: width, configurable: true }, naturalHeight: { value: height, configurable: true } });
  fireEvent.load(image);
}
const picture = (extra: Partial<CanvasMaterial> = {}) => sampleMaterial({ kind: 'image', name: 'late.png', mime: 'image/png',
  width: 520, height: 400, layoutRevision: 0, ...extra });
it('does not resize undecoded or decoded-but-unfitted image geometry', async () => {
  const native = fakeNativeDesk([picture()]), api = native.api('test'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />), image = await within(view.container).findByRole('img', { name: 'late.png' });
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 600, clientY: 250 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 700, clientY: 250 }); fireEvent.pointerUp(window, { pointerId: 2, clientX: 700, clientY: 250 });
  await act(async () => {}); expect(api.updateLayout).not.toHaveBeenCalled();
  // The DOM can already know dimensions before its load callback has fitted the frame.
  Object.defineProperties(image, { complete: { value: true }, naturalWidth: { value: 2000 }, naturalHeight: { value: 1000 } });
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 600, clientY: 250 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 700, clientY: 250 }); fireEvent.pointerUp(window, { pointerId: 2, clientX: 700, clientY: 250 });
  await act(async () => {}); expect(api.updateLayout).not.toHaveBeenCalled(); view.unmount();
});

it('fits a decoded image once then resizes with its actual intrinsic ratio', async () => {
  const native = fakeNativeDesk([picture()]), api = native.api('test'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />), image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(image); });
  expect(native.state().materials[0].width).toBe(680); expect(native.state().materials[0].height).toBe(376);
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 600, clientY: 250 }); await act(async () => {});
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 700, clientY: 250 }); fireEvent.pointerUp(window, { pointerId: 2, clientX: 700, clientY: 250 });
  await waitFor(() => expect(native.state().materials[0].width).toBe(780));
  const final = native.state().materials[0]; expect(final.height).toBe(426);
  expect(final.contentRevision).toBe(0); expect(final.dirty).toBe(false); expect(new TextDecoder().decode(final.bytes)).toBe('original');
  view.unmount();
});

it('late decoding after committed movement preserves width and position and repairs only height', async () => {
  const native = fakeNativeDesk([picture()]), api = native.api('test'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />), image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { await api.updateLayout('one-material', { position: { x: 600, y: 72 } }); });
  vi.mocked(api.updateLayout).mockClear(); await act(async () => { decoded(image); });
  expect(api.updateLayout).toHaveBeenCalledExactlyOnceWith('one-material', { width: 520, height: 296, baseRevision: 1 });
  expect(native.state().materials[0].position).toEqual({ x: 600, y: 72 }); expect(native.state().materials[0].width).toBe(520);
  view.unmount();
});

it('fits from the optimistic current point while a pending position-only drag survives the direct CAS', async () => {
  const native = fakeNativeDesk([picture()]), api = native.api('test'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={{ ...state(), bounds: { x: 0, y: 0, width: 1500, height: 900 } }} />);
  const image = await within(view.container).findByRole('img', { name: 'late.png' });
  fireEvent.click(view.getByTestId('drag-in-progress')); await act(async () => { decoded(image); });
  await waitFor(() => expect(native.state().materials[0].position.x).toBe(1100));
  expect(api.updateLayout).toHaveBeenCalledWith('one-material', { width: 376, height: 224, baseRevision: 0 });
  expect(native.state().materials[0].width).toBe(376); expect(native.state().materials[0].height).toBe(224); view.unmount();
});

it('a late initial fit loses CAS to a ready view resize and never resends old dimensions with a new revision', async () => {
  const native = fakeNativeDesk([picture()]), api = native.api('test'), remote = native.api('ready'); window.nekoCanvasDesk = api;
  const original = api.updateLayout; let release!: () => void;
  api.updateLayout = vi.fn(async (id, patch) => {
    if (patch.baseRevision === 0) await new Promise<void>(resolve => { release = resolve; });
    return original(id, patch);
  });
  const view = render(<CanvasSurface state={state()} />), image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(image); }); expect(api.updateLayout).toHaveBeenCalledOnce();
  await act(async () => { await remote.updateLayout('one-material', { position: { x: 300, y: 72 }, width: 800, height: 436 }); });
  await act(async () => { release(); }); expect(api.updateLayout).toHaveBeenCalledOnce();
  const final = native.state().materials[0]; expect(final.width).toBe(800); expect(final.height).toBe(436); expect(final.position.x).toBe(300);
  view.unmount();
});

it('fits when a decoded hidden image becomes visible and leaves matching retained image geometry alone', async () => {
  const native = fakeNativeDesk([picture({ position: { x: 1100, y: 72 } })]), api = native.api('test'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />), image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(image); }); expect(api.updateLayout).not.toHaveBeenCalled();
  view.rerender(<CanvasSurface state={state(1000)} />); await waitFor(() => expect(api.updateLayout).toHaveBeenCalledOnce()); view.unmount();
  const saved = fakeNativeDesk([picture({ width: 400, height: 236, layoutRevision: 7 })]), savedApi = saved.api('new'); window.nekoCanvasDesk = savedApi;
  const restored = render(<CanvasSurface state={state()} />), loaded = await within(restored.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(loaded); }); expect(savedApi.updateLayout).not.toHaveBeenCalled(); restored.unmount();
});

it('does not fit a new image content revision using the old decoded source or resize it before the new source loads', async () => {
  const native = fakeNativeDesk([picture({ width: 400, height: 236, layoutRevision: 7 })]), api = native.api('test'); window.nekoCanvasDesk = api;
  const view = render(<CanvasSurface state={state()} />), image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(image); }); expect(api.updateLayout).not.toHaveBeenCalled();
  const before = image.getAttribute('src'), owner = await api.claim('one-material'); if (owner.status !== 'success') throw Error('fixture claim');
  await act(async () => { await api.updateContent('one-material', { claimId: owner.claimId, baseRevision: 0, bytes: new TextEncoder().encode('new image'), dirty: false }); });
  await waitFor(() => expect(image.getAttribute('src')).not.toBe(before)); expect(api.updateLayout).not.toHaveBeenCalled();
  // Leave old DOM dimensions/complete=true in place to expose an accidental stale-source fit.
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 600, clientY: 250 });
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 700, clientY: 250 }); fireEvent.pointerUp(window, { pointerId: 2, clientX: 700, clientY: 250 });
  await act(async () => {}); expect(api.updateLayout).not.toHaveBeenCalled();
  await act(async () => { decoded(image, 1000, 2000); });
  expect(api.updateLayout).toHaveBeenCalledExactlyOnceWith('one-material', { width: 400, height: 836, baseRevision: 7 });
  expect(native.state().materials[0].contentRevision).toBe(1); expect(native.state().materials[0].dirty).toBe(false); view.unmount();
});

it.each(['EACCES', 'write_failed', 'throw'])('an image fit %s preserves the material and offers one explicit retry using the current layout', async failure => {
  const native = fakeNativeDesk([picture()]), api = native.api('test'); window.nekoCanvasDesk = api;
  const update = api.updateLayout;
  api.updateLayout = vi.fn().mockImplementationOnce(async () => {
    if (failure === 'throw') throw Error('write failed');
    return { status: 'failed', error: failure };
  }).mockImplementation(update);
  const view = render(<CanvasSurface state={state()} />), image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(image); });
  const retry = await within(view.container).findByRole('button', { name: 'Retry' });
  expect(within(view.container).getByRole('status').textContent).toContain('could not be retained');
  expect(api.updateLayout).toHaveBeenCalledOnce();
  const retained = native.state().materials[0];
  expect(retained.width).toBe(520); expect(retained.height).toBe(400); expect(retained.layoutRevision).toBe(0);
  expect(retained.position).toEqual({ x: 80, y: 72 }); expect(retained.contentRevision).toBe(0); expect(retained.dirty).toBe(false);
  expect(new TextDecoder().decode(retained.bytes)).toBe('original');
  fireEvent.click(retry); await waitFor(() => expect(native.state().materials[0].height).toBe(376));
  expect(api.updateLayout).toHaveBeenCalledTimes(2); expect(within(view.container).queryByRole('button', { name: 'Retry' })).toBeNull();
  expect(within(view.container).getByRole('status').textContent).not.toContain('could not be retained');
  expect(native.state().materials[0].contentRevision).toBe(0); expect(native.state().materials[0].position).toEqual({ x: 80, y: 72 });
  const handle = view.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 600, clientY: 250 }); await act(async () => {});
  fireEvent.pointerMove(window, { pointerId: 2, clientX: 700, clientY: 250 }); fireEvent.pointerUp(window, { pointerId: 2, clientX: 700, clientY: 250 });
  await waitFor(() => expect(native.state().materials[0].width).toBe(780)); expect(native.state().materials[0].height).toBe(426);
  view.unmount();
});

it('an explicit image fit retry reads the current optimistic point rather than resending the failed placement', async () => {
  const native = fakeNativeDesk([picture()]), api = native.api('test'); window.nekoCanvasDesk = api;
  const update = api.updateLayout;
  api.updateLayout = vi.fn().mockResolvedValueOnce({ status: 'failed', error: 'EACCES' }).mockImplementation(update);
  const view = render(<CanvasSurface state={{ ...state(), bounds: { x: 0, y: 0, width: 1500, height: 900 } }} />);
  const image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(image); }); const retry = await within(view.container).findByRole('button', { name: 'Retry' });
  fireEvent.click(view.getByTestId('drag-in-progress')); fireEvent.click(retry);
  await waitFor(() => expect(native.state().materials[0].position.x).toBe(1100));
  expect(api.updateLayout).toHaveBeenCalledWith('one-material', { width: 376, height: 224, baseRevision: 0 });
  expect(native.state().materials[0].width).toBe(376); expect(native.state().materials[0].height).toBe(224);
  view.unmount();
});

it('an image layout conflict waits quietly for native state instead of retrying the old dimensions', async () => {
  const native = fakeNativeDesk([picture()]), api = native.api('test'), remote = native.api('remote'); window.nekoCanvasDesk = api;
  api.updateLayout = vi.fn(async () => ({ status: 'failed' as const, error: 'layout_conflict' }));
  const view = render(<CanvasSurface state={state()} />), image = await within(view.container).findByRole('img', { name: 'late.png' });
  await act(async () => { decoded(image); }); expect(api.updateLayout).toHaveBeenCalledOnce();
  expect(within(view.container).queryByRole('button', { name: 'Retry' })).toBeNull();
  expect(within(view.container).getByRole('status').textContent).not.toContain('could not be retained');
  await act(async () => { await remote.updateLayout('one-material', { width: 800, height: 436 }); });
  expect(api.updateLayout).toHaveBeenCalledOnce(); expect(native.state().materials[0].width).toBe(800); view.unmount();
});

it('reveals the 125% Letter report only after the requested viewport contains its paper', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'letter.docx', kind: 'word', width: 646, height: 680 })]);
  window.nekoCanvasDesk = native.api('word');
  const paper = { x: .474999994, y: 0, width: 644.6375122, height: 834.2374878 };
  let width = 646;
  let callbacks!: Parameters<typeof mountWord>[3];
  vi.mocked(mountWord).mockImplementation(async (frame, _bytes, _name, listener) => {
    Object.defineProperty(frame, 'clientWidth', { get: () => width });
    callbacks = listener;
    listener.onRegions([paper], paper);
    return wordSession();
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(view.container.querySelector('iframe')?.style.width).toBe('645px'));
  const frame = view.container.querySelector('iframe')!;
  expect(frame.style.clipPath).toBe('inset(50%)');
  for (width of [644, 647, 645, 645.6000366, 646]) {
    await act(async () => { callbacks.onRegions([paper], paper); });
    expect(view.container.querySelectorAll('.nk-canvas-edit-gate')).toHaveLength(width > 645 && width <= 646 ? 1 : 0);
  }
  expect(frame.style.clipPath).toContain('h644.6375122');
  view.unmount();
});

it('contains the complete high-zoom paper in the logical viewport before revealing its projection', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'large.docx', kind: 'word', width: 650, height: 680 })]);
  window.nekoCanvasDesk = native.api('word'); let width = 650;
  let callbacks!: Parameters<typeof mountWord>[3];
  vi.mocked(mountWord).mockImplementation(async (frame, _bytes, _name, listener) => {
    Object.defineProperty(frame, 'clientWidth', { get: () => width }); callbacks = listener;
    listener.onRegions([{ x: 0, y: 0, width: 650, height: 644 }], { x: -287, y: 0, width: 1224, height: 3200 });
    return wordSession();
  });
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(view.container.querySelector('iframe')?.style.width).toBe('1224px'));
  expect(view.container.querySelector('iframe')?.style.clipPath).toBe('inset(50%)');
  expect(view.container.querySelectorAll('.nk-canvas-edit-gate')).toHaveLength(0);
  width = 1223;
  await act(async () => { callbacks.onRegions([{ x: 0, y: 0, width: 1223, height: 644 }], { x: -.5, y: 0, width: 1224, height: 3200 }); });
  expect(view.container.querySelector('iframe')?.style.clipPath).toBe('inset(50%)');
  width = 1224;
  await act(async () => { callbacks.onRegions([{ x: 0, y: 0, width: 1224, height: 644 }], { x: 0, y: 0, width: 1224, height: 3200 }); });
  const frame = view.container.querySelector('iframe')!;
  expect(frame.style.transform).toBe(`scale(${650 / 1224})`); expect(frame.style.left).toBe('0px');
  expect(frame.style.clipPath).toContain('M0 0h1224');
  expect(parseFloat(view.container.querySelector<HTMLElement>('.nk-canvas-edit-gate')!.style.width)).toBeCloseTo(650);
  expect(view.container.querySelector('header')?.getAttribute('style')).toBeNull(); view.unmount();
});

it('routes a real component zoom change through the existing frame layout while restoration only establishes its reading baseline', async () => {
  let current: WordViewState = { version: 1, zoom: .5, page: 1, scroll: { top: 0, left: 0 }, selection: null, undoTransfer: false, viewportWidth: 650 };
  const native = fakeNativeDesk([sampleMaterial({ name: 'zoom.docx', kind: 'word', width: 650, height: 680, editorState: current })]);
  const api = native.api('word'); window.nekoCanvasDesk = api;
  const session = wordSession(); session.getSession = vi.fn(async () => current);
  session.restoreSession = vi.fn(async state => { current = state; });
  let callbacks!: Parameters<typeof mountWord>[3];
  vi.mocked(mountWord).mockImplementation(async (_frame, _bytes, _name, listener) => {
    callbacks = listener; listener.onRegions([{ x: 0, y: 0, width: 408, height: 644 }], { x: 0, y: 0, width: 408, height: 3000 }); return session;
  });
  const view = render(<CanvasSurface state={state()} />); await waitFor(() => expect(session.getSession).toHaveBeenCalled());
  expect(api.updateLayout).not.toHaveBeenCalled(); await claim(view.container);
  await act(async () => {
    callbacks.onSessionChange?.({ ...current, zoom: .75 });
    callbacks.onSessionChange?.({ ...current, zoom: 1 });
  });
  await waitFor(() => expect(native.state().materials[0].width).toBe(1300));
  expect(api.updateLayout).toHaveBeenCalledExactlyOnceWith('one-material', { width: 1300 });
  expect(native.state().materials[0].height).toBe(680); expect(native.state().materials[0].position).toEqual({ x: 80, y: 72 });
  view.unmount();
});

it('does not route component Save or Save As into the separate Export copy operation', async () => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'trial.docx', kind: 'word', dirty: true })]); window.nekoCanvasDesk = native.api('word');
  const exportCopy = vi.fn(async () => ({ status: 'cancelled' as const }));
  window.nekoCanvasFiles = { open: async () => ({ status: 'cancelled' }), exportCopy };
  vi.mocked(mountWord).mockImplementation(async () => wordSession());
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(vi.mocked(mountWord)).toHaveBeenCalled());
  const callbacks = vi.mocked(mountWord).mock.calls[0][3];
  act(() => { callbacks.onSave('save'); callbacks.onSave('saveAs'); });
  expect(exportCopy).not.toHaveBeenCalled(); expect(native.state().materials[0].dirty).toBe(true);
  expect(within(view.container).getByRole('status').textContent).toContain('Export copy'); view.unmount();
});

it.each([true, false])('retains the second Word click only while the document remains focused (%s)', async focused => {
  const native = fakeNativeDesk([sampleMaterial({ name: 'handoff.docx', kind: 'word' })]);
  const source = native.api('source'), destination = native.api('destination'); window.nekoCanvasDesk = destination;
  const owner = await source.claim('one-material');
  if (owner.status !== 'success') throw Error(owner.error);
  source.onCheckpoint(async () => { await source.updateContent('one-material', { claimId: owner.claimId, baseRevision: 0,
    bytes: new Uint8Array([8, 9]), dirty: true }); });
  let finish!: (session: WordSession) => void;
  vi.mocked(mountWord).mockImplementationOnce(async (_frame, _bytes, _name, callbacks) => {
    callbacks.onRegions([{ x: 0, y: 0, width: 650, height: 644 }], { x: 0, y: 0, width: 650, height: 2000 });
    return wordSession();
  }).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const view = render(<CanvasSurface state={state()} />);
  await waitFor(() => expect(view.container.querySelector('.nk-canvas-edit-gate')).not.toBeNull());
  const gate = view.container.querySelector('.nk-canvas-edit-gate')!;
  fireEvent.pointerDown(gate, { button: 0, pointerId: 1, clientX: 120, clientY: 140 });
  fireEvent.mouseDown(gate, { button: 0, detail: 1 }); fireEvent.pointerUp(gate, { pointerId: 1, clientX: 120, clientY: 140 });
  await waitFor(() => expect(vi.mocked(mountWord)).toHaveBeenCalledTimes(2)); expect(gate.isConnected).toBe(true);
  fireEvent.pointerDown(gate, { button: 0, pointerId: 2, clientX: 120, clientY: 140 });
  fireEvent.mouseDown(gate, { button: 0, detail: 2 });
  const documentFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(focused);
  fireEvent(window, new Event('blur'));
  fireEvent.pointerUp(gate, { pointerId: 2, clientX: 120, clientY: 140 });
  documentFocus.mockRestore();
  await act(async () => { finish(wordSession()); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 25)); });
  expect(destination.replayGesture).toHaveBeenCalledTimes(focused ? 2 : 0);
  if (focused) expect(vi.mocked(destination.replayGesture!).mock.calls[1][1]).toMatchObject({ frame: true, clickCount: 2 });
  view.unmount();
});


it('camera zoom converts resize distances and file placement without rewriting material content', async () => {
  const native = fakeNativeDesk(undefined, { x: 0, y: 0, zoom: .5, bounds: { x: 0, y: 0, width: 1000, height: 900 } });
  const api = native.api('view'); window.nekoCanvasDesk = api;
  const open = vi.fn(async () => ({ status: 'cancelled' as const })); window.nekoCanvasFiles = { open, exportCopy: vi.fn() };
  const rendered = render(<CanvasSurface showAdd state={state()} />); await readyCode(rendered.container);
  const before = native.state().materials[0];
  const handle = rendered.container.querySelector('.nk-canvas-resize-e')!;
  fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 300, clientY: 150 });
  fireEvent.pointerMove(window, { pointerId: 1, clientX: 350, clientY: 150 });
  fireEvent.pointerUp(window, { button: 0, pointerId: 1, clientX: 350, clientY: 150 });
  await waitFor(() => expect(native.state().materials[0].width).toBe(before.width + 100));
  expect(native.state().materials[0].contentRevision).toBe(0); expect(native.state().materials[0].dirty).toBe(false);
  fireEvent.click(within(rendered.container).getByRole('button', { name: 'Add material' }));
  await waitFor(() => expect(open).toHaveBeenCalledWith({ point: { x: 160, y: 144 } }));
  rendered.unmount();
});

it('leaves the resident desk and its materials mounted without the add or drop target by default', async () => {
  window.nekoCanvasDesk = fakeNativeDesk().api('hidden-entry');
  const view = render(<CanvasSurface state={state()} />);
  await readyCode(view.container);
  expect(view.container.querySelector('.nk-canvas-add')).toBeNull();
  expect(view.container.querySelector('.nk-canvas-tools')).not.toHaveAttribute('data-neko-canvas-surface');
  expect(view.getByRole('button', { name: 'Export copy…' })).toBeEnabled();
});

it.each([false, true])('clears only the matching retention error after retry (later message: %s)', async later => {
  const api = fakeNativeDesk().api('full'); window.nekoCanvasDesk = api;
  window.nekoCanvasFiles = { open: async () => ({ status: 'failed', error: 'workdesk_full' }), exportCopy: vi.fn() };
  const view = render(<CanvasSurface showAdd state={state()} />);
  const editor = await readyCode(view.container); await claim(view.container);
  vi.mocked(api.updateContent).mockResolvedValueOnce({ status: 'failed', error: 'workdesk_full' });
  await act(async () => { fireEvent.input(editor); });
  expect(view.getByRole('status')).toHaveTextContent('Export a copy');
  if (later) {
    await act(async () => { fireEvent.click(view.getByRole('button', { name: 'Add material' })); });
    expect(view.getByRole('status')).toHaveTextContent('content limit');
  }
  await act(async () => { fireEvent.pointerUp(window); });
  expect(api.updateContent).toHaveBeenCalledTimes(2);
  expect(view.getByRole('status').textContent).toBe(later ? 'The canvas has reached its content limit.' : '');
  view.unmount();
});

it('does not clear a retention error raised while a successful drop is pending', async () => {
  const api = fakeNativeDesk().api('drop');
  window.nekoCanvasDesk = api;
  let finish!: () => void;
  const pending = new Promise<void>(resolve => { finish = resolve; });
  window.nekoCanvasFiles = { open: vi.fn(), exportCopy: vi.fn(),
    importFiles: async () => { await pending; return { status: 'success' }; } };
  const view = render(<CanvasSurface showAdd state={state()} />);
  const editor = await readyCode(view.container);
  fireEvent.keyDown(view.container.querySelector('.nk-canvas-edit-gate')!, { key: 'Enter' });
  await waitFor(() => expect(view.container.querySelector('.nk-canvas-edit-gate')).toBeNull());
  fireEvent.drop(view.getByRole('button', { name: 'Add material' }), { dataTransfer: { files: [new File(['a'], 'a')] } });
  vi.mocked(api.updateContent).mockResolvedValue({ status: 'failed', error: 'canvas_material_too_large' });
  await act(async () => { fireEvent.input(editor); });
  expect(api.updateContent).toHaveBeenCalled();
  await act(async () => { finish(); });
  expect(view.getByRole('status')).toHaveTextContent('too large to retain');
});

it('lists both committed and failed drop entries and only asks to retry failures', async () => {
  const native = fakeNativeDesk([]); window.nekoCanvasDesk = native.api('import');
  const importFiles = vi.fn(async () => {
    native.add(sampleMaterial({ id: 'first', name: 'same.txt' }));
    return { status: 'failed' as const, error: 'import_failed', results: [
      { index: 0, name: 'same.txt', status: 'success' as const, id: 'first' },
      { index: 1, name: 'same.txt', status: 'failed' as const, error: 'canvas_material_too_large', maxBytes: 64 * 1024 * 1024 },
    ] };
  });
  window.nekoCanvasFiles = { open: vi.fn(), importFiles, exportCopy: vi.fn() };
  const view = render(<CanvasSurface showAdd state={state()} />), plus = view.getByRole('button', { name: 'Add material' });
  await waitFor(() => expect(plus).not.toBeDisabled());
  fireEvent.drop(plus, { dataTransfer: { files: [new File(['fit'], 'same.txt'), new File(['fixture'], 'same.txt')] } });
  await waitFor(() => expect(view.getByRole('status')).toHaveTextContent('Imported 1 of 2 files.'));
  const status = within(view.getByRole('status'));
  const rows = status.getAllByRole('listitem');
  expect(rows[0]).toHaveTextContent('same.txt: Imported');
  expect(rows[1]).toHaveTextContent('same.txt: File exceeds the 64 MiB limit.');
  expect(status.getByText('To retry, drop only the files that failed.')).toBeInTheDocument();
  expect(importFiles).toHaveBeenCalledTimes(1);
  expect(native.state().materials.map(item => item.id)).toEqual(['first']);
});

it('explains the host size limit on native open and keeps the fallback for an older host', async () => {
  const native = fakeNativeDesk([]); window.nekoCanvasDesk = native.api('open');
  const open = vi.fn()
    .mockResolvedValueOnce({ status: 'failed', error: 'canvas_material_too_large', maxBytes: 64 * 1024 * 1024 })
    .mockResolvedValueOnce({ status: 'failed', error: 'open_failed' });
  window.nekoCanvasFiles = { open, exportCopy: vi.fn() };
  const view = render(<CanvasSurface showAdd state={state()} />), plus = view.getByRole('button', { name: 'Add material' });
  await waitFor(() => expect(plus).not.toBeDisabled());
  fireEvent.click(plus);
  await waitFor(() => expect(view.getByRole('status')).toHaveTextContent('File exceeds the 64 MiB limit.'));
  fireEvent.click(plus);
  await waitFor(() => expect(view.getByRole('status')).toHaveTextContent('The file could not be opened.'));
});
