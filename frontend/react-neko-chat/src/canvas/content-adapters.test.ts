import { afterEach, expect, it, vi } from 'vitest';
import { waitFor } from '@testing-library/react';
import { EDITOR_REQUEST_TIMEOUT_MS, loadCodeEditor, mountWord } from './content-adapters';

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); document.body.replaceChildren(); });

it('expires one shared CodeMirror load, removes the script and allows a fresh retry', async () => {
  vi.useFakeTimers();
  const first = loadCodeEditor(), script = document.head.querySelector('script[src*="codemirror.js"]')!;
  expect(loadCodeEditor()).toBe(first);
  const expired = expect(first).rejects.toThrow('timed out');
  await vi.advanceTimersByTimeAsync(EDITOR_REQUEST_TIMEOUT_MS); await expired;
  expect(script.isConnected).toBe(false);
  const retry = loadCodeEditor();
  script.dispatchEvent(new Event('load'));
  const next = document.head.querySelector('script[src*="codemirror.js"]')!;
  expect(next).not.toBe(script);
  next.dispatchEvent(new Event('error'));
  await expect(retry).rejects.toThrow('could not be loaded');
  expect(next.isConnected).toBe(false); expect(vi.getTimerCount()).toBe(0);
});

it('accepts only the opaque editor frame and its own token/request, and releases pending operations on destroy', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, text: async () => '// trusted vendor fixture' })));
  const frame = document.createElement('iframe');
  document.body.append(frame);
  const post = vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation(() => {});
  const callbacks = { onChange: vi.fn(), onError: vi.fn(), onSave: vi.fn(), onOpen: vi.fn(), onGesture: vi.fn(), onRegions: vi.fn() };
  const controller = new AbortController();
  const mounted = mountWord(frame, new Uint8Array([1]), 'note.docx', callbacks, controller.signal);
  await waitFor(() => expect(frame.srcdoc).toContain('neko-canvas-word'));
  expect(frame.getAttribute('sandbox')).toBe('allow-scripts');
  frame.dispatchEvent(new Event('load'));
  await waitFor(() => expect(post).toHaveBeenCalled());
  const init = post.mock.calls[0][0] as { channel: string; token: string; id: number };
  const emit = (source: Window, extra: object, origin = 'null') => window.dispatchEvent(new MessageEvent('message', {
    source, origin, data: { ...init, ...extra },
  }));
  emit(window, { type: 'event', event: 'open', id: 1 });
  emit(frame.contentWindow!, { type: 'event', event: 'open', id: 1, token: 'wrong' });
  emit(frame.contentWindow!, { type: 'event', event: 'open', id: 1 }, 'https://other.example');
  expect(callbacks.onOpen).not.toHaveBeenCalled();
  emit(frame.contentWindow!, { type: 'result' });
  const session = await mounted;
  emit(frame.contentWindow!, { type: 'event', event: 'gesture', active: true, id: 1 });
  expect(callbacks.onGesture).toHaveBeenCalledWith(true);
  Object.defineProperty(frame, 'clientWidth', { value: 200 });
  Object.defineProperty(frame, 'clientHeight', { value: 100 });
  emit(frame.contentWindow!, { type: 'event', event: 'regions', id: 2, viewport: { width: 200, height: 100 },
    rects: [{ x: -10, y: -20, width: 50, height: 40 }, { x: 190, y: 90, width: 1000, height: 1000 },
      { x: 0, y: 0, width: Infinity, height: 20 }, { x: '0', y: 0, width: 20, height: 20 }] });
  expect(callbacks.onRegions).toHaveBeenLastCalledWith([{ x: 0, y: 0, width: 40, height: 20 }, { x: 190, y: 90, width: 10, height: 10 }]);
  emit(frame.contentWindow!, { type: 'event', event: 'regions', id: 3, viewport: { width: 200, height: 100 },
    rects: [{ x: 5, y: 0, width: 190, height: 100 }], documentRegion: { x: 5, y: 0, width: 190, height: 100 } });
  expect(callbacks.onRegions).toHaveBeenLastCalledWith([{ x: 5, y: 0, width: 190, height: 100 }], { x: 5, y: 0, width: 190, height: 100 }, 200);
  emit(frame.contentWindow!, { type: 'event', event: 'regions', id: 4, viewport: { width: 999, height: 100 },
    rects: [{ x: 0, y: 0, width: 200, height: 100 }] });
  expect(callbacks.onRegions).toHaveBeenCalledTimes(2);
  emit(frame.contentWindow!, { type: 'event', event: 'regions', id: 5, viewport: { width: 200, height: 100 },
    rects: [{ x: 5, y: 0, width: 190, height: 100 }], documentRegion: { x: 5, y: -200, width: 190, height: 900 } });
  expect(callbacks.onRegions).toHaveBeenLastCalledWith([{ x: 5, y: 0, width: 190, height: 100 }], { x: 5, y: -200, width: 190, height: 900 }, 200);
  const pending = session.exportDocx();
  session.destroy();
  await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
  expect(callbacks.onGesture).toHaveBeenLastCalledWith(false);
  expect(callbacks.onRegions).toHaveBeenLastCalledWith([]);
  emit(frame.contentWindow!, { type: 'event', event: 'open', id: 2 });
  expect(callbacks.onOpen).not.toHaveBeenCalled();
});

const viewState = { version: 1 as const, zoom: 0.5, page: 2, scroll: { top: 60, left: 0 },
  selection: { from: 3, to: 8 }, undoTransfer: false as const };
type Request = { channel: string; token: string; id: number; command: string };
async function mockEditor(auto = false, onNew?: (content: { bytes: Uint8Array; name: string; mime: string }) => void) {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, text: async () => '// trusted fixture' })));
  const frame = document.createElement('iframe'); document.body.append(frame);
  const post = vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation(() => {});
  const callbacks = { onChange: vi.fn(), onError: vi.fn(), onSave: vi.fn(), onOpen: vi.fn(), onGesture: vi.fn(), onRegions: vi.fn(),
    onCheckpoint: auto ? vi.fn() : undefined, onSessionChange: vi.fn(), onNew };
  const controller = new AbortController();
  const mounted = mountWord(frame, new Uint8Array([99]), 'draft.docx', callbacks, controller.signal, { timeoutMs: 1000 });
  await waitFor(() => expect(frame.srcdoc).toContain('neko-canvas-word'));
  frame.dispatchEvent(new Event('load'));
  await waitFor(() => expect(post).toHaveBeenCalled());
  const init = post.mock.calls[0][0] as Request;
  const emit = (extra: object) => window.dispatchEvent(new MessageEvent('message', {
    source: frame.contentWindow!, origin: 'null', data: { ...init, ...extra },
  }));
  const requests = () => post.mock.calls.map(call => call[0] as Request);
  const reply = (request: Request, extra: object) => emit({ type: 'result', id: request.id, ...extra });
  reply(init, {});
  return { frame, callbacks, controller, session: await mounted, emit, requests, reply,
    last: () => requests()[requests().length - 1] };
}

it('discards delayed pre-resize reports and retains the fractional column on consecutive new reports', async () => {
  const h = await mockEditor();
  Object.defineProperty(h.frame, 'clientWidth', { value: 646 });
  Object.defineProperty(h.frame, 'clientHeight', { value: 640 });
  h.frame.style.width = '645px';
  await waitFor(() => expect(h.last().command).toBe('measure'));
  const column = { x: .474999994, y: 0, width: 644.6375122, height: 834 };
  const viewport = { width: 645.6000366, height: 640.4 };
  const rects = [{ ...column, height: viewport.height }];
  const report = (id: number, layoutEpoch: number) => h.emit({ type: 'event', event: 'regions', id,
    layoutEpoch, viewport, documentRegion: column, rects });
  report(1, 0);
  expect(h.callbacks.onRegions).not.toHaveBeenCalled();
  for (const id of [2, 3, 4]) {
    report(id, 1);
    expect(h.callbacks.onRegions).toHaveBeenLastCalledWith(rects, column, viewport.width);
  }
  report(5, 0);
  expect(h.callbacks.onRegions).toHaveBeenCalledTimes(3);
  h.session.destroy();
});

it('aborts a shared checkpoint even after the response reached an unfinished callback', async () => {
  const h = await mockEditor(true);
  let complete!: () => void;
  h.callbacks.onCheckpoint!.mockImplementation(() => new Promise<void>(resolve => { complete = resolve; }));
  const pending = Promise.allSettled([h.session.checkpoint(), h.session.checkpoint()]);
  h.reply(h.last(), { data: { bytes: new Uint8Array([1]).buffer, session: viewState } });
  await waitFor(() => expect(h.callbacks.onCheckpoint).toHaveBeenCalledOnce());
  h.session.destroy();
  for (const result of await pending) expect(result).toMatchObject({ status: 'rejected', reason: { name: 'AbortError' } });
  complete(); await Promise.resolve(); expect(h.callbacks.onError).not.toHaveBeenCalled();
});

it('serializes Word checkpoints and discards an old export when a newer user change arrives', async () => {
  const h = await mockEditor(true);
  h.emit({ type: 'event', event: 'change', id: 1 });
  const pending = h.session.checkpoint();
  expect(h.requests().filter(request => request.command === 'checkpoint')).toHaveLength(1);
  h.emit({ type: 'event', event: 'change', id: 2 });
  h.reply(h.last(), { data: { bytes: new Uint8Array([1]).buffer, session: viewState } });
  await waitFor(() => expect(h.requests().filter(request => request.command === 'checkpoint')).toHaveLength(2));
  expect(h.callbacks.onCheckpoint).not.toHaveBeenCalled();
  h.reply(h.last(), { data: { bytes: new Uint8Array([2, 3]).buffer, session: viewState } });
  const current = await pending;
  expect([...current.bytes]).toEqual([2, 3]); expect(current.revision).toBe(2);
  expect(h.callbacks.onCheckpoint).toHaveBeenCalledTimes(1);
  expect(h.callbacks.onChange).toHaveBeenCalledTimes(2);
  h.session.destroy();
});

it('routes Word New to a distinct material payload and retains the open editor if unavailable', async () => {
  const onNew = vi.fn(), h = await mockEditor(false, onNew);
  h.emit({ type: 'event', event: 'new', id: 1, name: 'new.docx', bytes: new Uint8Array([7, 8]).buffer });
  expect(onNew).toHaveBeenCalledTimes(1);
  expect(onNew.mock.calls[0][0]).toMatchObject({ name: 'new.docx', mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' });
  expect([...onNew.mock.calls[0][0].bytes]).toEqual([7, 8]);
  expect(h.callbacks.onChange).not.toHaveBeenCalled();
  h.session.destroy();
  const unavailable = await mockEditor();
  unavailable.emit({ type: 'event', event: 'new', id: 1, name: 'new.docx', bytes: new Uint8Array([1]).buffer });
  expect(unavailable.callbacks.onError).toHaveBeenCalledWith(expect.objectContaining({ message: 'Creating a document is unavailable' }));
  const stillOpen = unavailable.session.getSession();
  unavailable.reply(unavailable.last(), { data: viewState });
  expect(await stillOpen).toEqual(viewState);
  unavailable.session.destroy();
});

it('a failed Word export rejects without returning original bytes, and a later attempt can succeed', async () => {
  const h = await mockEditor();
  const failed = h.session.exportDocx();
  const failure = expect(failed).rejects.toThrow('Document operation failed');
  h.reply(h.last(), { error: 'failed' }); await failure;
  const retry = h.session.checkpoint();
  h.reply(h.last(), { data: { bytes: new Uint8Array([7]).buffer, session: viewState } });
  expect([...(await retry).bytes]).toEqual([7]);
  h.session.destroy();
});

it('a document operation error rejects pending output but leaves the live editor available for retry', async () => {
  const h = await mockEditor();
  const pending = h.session.checkpoint(), failure = expect(pending).rejects.toThrow('Document operation failed');
  h.emit({ type: 'event', event: 'error', id: 1 }); await failure;
  const retry = h.session.checkpoint();
  h.reply(h.last(), { data: { bytes: new Uint8Array([8, 9]).buffer, session: viewState } });
  expect([...(await retry).bytes]).toEqual([8, 9]);
  expect(h.callbacks.onError).toHaveBeenCalledWith(expect.objectContaining({ message: 'Document operation failed' }));
  h.session.destroy();
});

it('times out a missing Word reply and clears the busy checkpoint for retry', async () => {
  const h = await mockEditor();
  vi.useFakeTimers();
  const pending = h.session.checkpoint();
  const failure = expect(pending).rejects.toThrow('Document operation timed out');
  await vi.advanceTimersByTimeAsync(1001); await failure;
  const retry = h.session.checkpoint();
  h.reply(h.last(), { data: { bytes: new Uint8Array([4]).buffer, session: viewState } });
  expect([...(await retry).bytes]).toEqual([4]);
  h.session.destroy();
});

it('rejects stale Word exports at the shared deadline under continuous input, then allows retry', async () => {
  const h = await mockEditor(); vi.useFakeTimers();
  const pending = h.session.checkpoint(), rejected = vi.fn(); pending.catch(rejected);
  for (let id = 1; id <= 2; id++) {
    await vi.advanceTimersByTimeAsync(400);
    h.emit({ type: 'event', event: 'change', id });
    h.reply(h.last(), { data: { bytes: new Uint8Array([id]).buffer, session: viewState } });
    await Promise.resolve();
  }
  await vi.advanceTimersByTimeAsync(201);
  await expect(pending).rejects.toThrow('timed out');
  expect(rejected).toHaveBeenCalledOnce();
  const retry = h.session.checkpoint();
  h.reply(h.last(), { data: { bytes: new Uint8Array([9]).buffer, session: viewState } });
  expect([...(await retry).bytes]).toEqual([9]); h.session.destroy();
});

it.each(['abort', 'navigation', 'frame-error'])('rejects pending Word operations on %s and releases gestures', async reason => {
  const h = await mockEditor();
  const pending = h.session.checkpoint(), failure = expect(pending).rejects.toMatchObject({ name: reason === 'abort' ? 'AbortError' : 'Error' });
  if (reason === 'abort') h.controller.abort();
  else h.frame.dispatchEvent(new Event(reason === 'navigation' ? 'load' : 'error'));
  await failure;
  expect(h.callbacks.onGesture).toHaveBeenLastCalledWith(false);
  expect(h.callbacks.onRegions).toHaveBeenLastCalledWith([]);
  await expect(h.session.checkpoint()).rejects.toThrow('Word editor unavailable');
});

it('validates reading state and restores via a bounded command without forcing focus', async () => {
  const h = await mockEditor();
  h.emit({ type: 'event', event: 'session', id: 1, session: viewState });
  h.emit({ type: 'event', event: 'session', id: 2, session: { ...viewState, zoom: Infinity } });
  expect(h.callbacks.onSessionChange).toHaveBeenCalledTimes(1);
  const restoring = h.session.restoreSession(viewState);
  expect(h.last()).toMatchObject({ command: 'restoreSession', focus: false, session: viewState });
  h.reply(h.last(), {}); await restoring;
  expect(h.callbacks.onChange).not.toHaveBeenCalled();
  h.session.destroy();
});

it('accepts a retained logical viewport and rejects invalid viewport metadata before sending a document command', async () => {
  const h = await mockEditor();
  const state = { ...viewState, viewportWidth: 650 };
  const restoring = h.session.restoreSession(state);
  expect(h.last()).toMatchObject({ command: 'restoreSession', session: state });
  h.reply(h.last(), {}); await restoring;
  const sent = h.requests().length;
  for (const viewportWidth of [0, -1, Infinity, NaN])
    await expect(h.session.restoreSession({ ...state, viewportWidth })).rejects.toThrow('Invalid document session');
  expect(h.requests()).toHaveLength(sent); h.session.destroy();
});

it.each(['asset', 'load', 'init'])('bounds an unresponsive Word %s during mount', async phase => {
  vi.useFakeTimers();
  vi.stubGlobal('fetch', vi.fn(() => phase === 'asset' ? new Promise(() => {})
    : Promise.resolve({ ok: true, text: async () => '// trusted fixture' })));
  const frame = document.createElement('iframe'); document.body.append(frame);
  vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation(() => {});
  const callbacks = { onChange: vi.fn(), onError: vi.fn(), onSave: vi.fn(), onOpen: vi.fn(), onGesture: vi.fn(), onRegions: vi.fn() };
  const pending = mountWord(frame, new Uint8Array([99]), 'note.docx', callbacks, new AbortController().signal, { timeoutMs: 20 });
  const failure = expect(pending).rejects.toThrow(phase === 'asset' ? 'Document asset timed out'
    : phase === 'load' ? 'Word editor frame timed out' : 'Document operation timed out');
  await vi.advanceTimersByTimeAsync(0);
  if (phase === 'init') frame.dispatchEvent(new Event('load'));
  await vi.advanceTimersByTimeAsync(21); await failure;
});
