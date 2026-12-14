import { expect, it, vi } from 'vitest';
import { replayMaterialGesture, replayMaterialWheel } from './material-input';
import { WorkdeskClient } from './workdesk-client';
import { fakeNativeDesk, sampleMaterial, textBytes } from './workdesk.test-support';

function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { promise, resolve }; }
it('retains reading metadata without retransmitting the file and never hides an oversized edit', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  const state = { ...await api.getState(), maxMaterialBytes: 3 };
  api.updateReadingState = vi.fn(async () => ({ status: 'success' as const, state }));
  const snapshot = vi.fn(async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('edited')) }));
  await client.start(api);
  client.register('one-material', { apply: vi.fn(), snapshot, readingState: async () => ({ scroll: 20 }) });
  await client.claim('one-material'); client.accept({ ...await api.getState(), maxMaterialBytes: 3 });
  client.changed('one-material', false); await client.flushAll();
  expect(snapshot).not.toHaveBeenCalled();
  expect(api.updateReadingState).toHaveBeenCalledOnce();
  client.changed('one-material'); await expect(client.flushAll()).rejects.toThrow('canvas_material_too_large');
  expect(api.updateContent).not.toHaveBeenCalled();
  expect(client.pending('one-material')).toBe(true); client.stop();
});

it('skips reading-only retention on an older host but still commits the next edit', async () => {
  const api = fakeNativeDesk().api('a'), client = new WorkdeskClient(vi.fn());
  delete api.updateReadingState;
  const snapshot = vi.fn(async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('draft')) }));
  await client.start(api); client.register('one-material', { apply: vi.fn(), snapshot, readingState: vi.fn() });
  await client.claim('one-material'); client.changed('one-material', false); await client.flushAll();
  expect(snapshot).not.toHaveBeenCalled(); expect(api.updateContent).not.toHaveBeenCalled();
  expect(client.pending('one-material')).toBe(false);
  client.changed('one-material'); await client.flushAll();
  expect(api.updateContent).toHaveBeenCalledOnce(); client.stop();
});

it('never acknowledges or exports a failed draft from a replacement editor', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  const id = 'one-material', snapshot = vi.fn();
  await client.start(api);
  client.register(id, { apply: vi.fn(), snapshot: vi.fn().mockRejectedValue(Error('frame failed')) });
  await client.claim(id); client.changed(id); await expect(client.flushAll()).rejects.toThrow('frame failed');
  client.register(id, null); client.register(id, { apply: vi.fn(), snapshot });
  await expect(native.checkpoint('a')).rejects.toThrow('editor-unavailable');
  await expect(client.claim(id)).rejects.toThrow('editor-unavailable');
  await expect(client.exportCurrent(id)).rejects.toThrow('editor-unavailable');
  expect(snapshot).not.toHaveBeenCalled(); expect(api.updateContent).not.toHaveBeenCalled();
  expect(client.pending(id)).toBe(true); expect(client.owns(id)).toBe(false); client.stop();
});

it('recovers when a prior write reached the host but the acknowledgement was lost', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  client.register('one-material', { apply: vi.fn(), snapshot: async () =>
    ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('local')) }) });
  await client.claim('one-material');
  const result = await api.claim('one-material');
  if (result.status !== 'success') throw Error(result.error);
  await api.updateContent('one-material', { claimId: result.claimId, baseRevision: 0,
    bytes: new Uint8Array(textBytes('confirmed')), dirty: true });
  client.changed('one-material');
  await expect(client.flushAll()).rejects.toThrow('draft_conflict');
  expect(new TextDecoder().decode((await client.exportCurrent('one-material')).bytes)).toBe('local');
  client.exportSaved('one-material'); await client.flushAll();
  expect(client.pending('one-material')).toBe(false);
  expect(new TextDecoder().decode((await client.claim('one-material')).bytes)).toBe('confirmed'); client.stop();
});

it('never reacquires a lost claim from background flush or overwrites another view, and can export the local rescue draft', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  client.register('one-material', { apply: vi.fn(), snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('local rescue')) }) });
  await client.claim('one-material');
  api.updateContent = vi.fn(async () => ({ status: 'failed' as const, error: 'stale_claim' }));
  client.changed('one-material'); await expect(client.flush('one-material')).rejects.toThrow('draft_conflict');
  const remote = sampleMaterial({ bytes: textBytes('newer remote'), contentRevision: 2, editingOwner: 'b', lastContentWriter: 'b' });
  client.accept({ revision: 2, ownerRevision: 3, clientId: 'a', materials: [remote] });
  vi.mocked(api.claim).mockClear();
  await expect(client.flushAll()).rejects.toThrow('draft_conflict');
  await expect(client.claim('one-material', true)).rejects.toThrow('draft_conflict');
  expect(api.claim).not.toHaveBeenCalled(); expect(api.updateContent).toHaveBeenCalledOnce();
  expect(new TextDecoder().decode((await client.exportCurrent('one-material')).bytes)).toBe('local rescue');
  expect(new TextDecoder().decode(client.material('one-material')!.bytes)).toBe('newer remote');
  // A cancelled or failed save keeps the draft protected; only a saved rescue copy releases it.
  expect(client.pending('one-material')).toBe(true);
  await expect(client.claim('one-material')).rejects.toThrow('draft_conflict');
  client.exportSaved('one-material');
  expect(client.pending('one-material')).toBe(false);
  await client.claim('one-material');
  expect(api.claim).toHaveBeenCalledOnce(); expect(client.owns('one-material')).toBe(true); client.stop();
});

it('does not mark an editor registered during restoration as ready; its next activation restores it', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  const restored = deferred<void>(), first = vi.fn(() => restored.promise), second = vi.fn(async () => {});
  const snapshot = async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('original')) });
  client.register('one-material', { apply: first, snapshot });
  const claimed = client.claim('one-material');
  await vi.waitFor(() => expect(first).toHaveBeenCalledOnce());
  client.register('one-material', { apply: second, snapshot });
  restored.resolve(); await claimed;
  expect(client.owns('one-material')).toBe(false); expect(second).not.toHaveBeenCalled();
  await client.claim('one-material');
  expect(second).toHaveBeenCalledOnce(); expect(client.owns('one-material')).toBe(true); client.stop();
});

it('keeps a successful claim when editor focus fails or stalls', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  const focus = vi.fn().mockRejectedValueOnce(Error('focus failed')).mockImplementation(() => new Promise(() => {}));
  client.register('one-material', { apply: vi.fn(), focus, snapshot: vi.fn() });
  await client.claim('one-material', true);
  expect(focus).toHaveBeenCalledOnce(); expect(client.owns('one-material')).toBe(true);
  vi.useFakeTimers();
  try {
    const stalled = client.claim('one-material', true), settled = vi.fn(); void stalled.then(settled);
    await vi.advanceTimersByTimeAsync(999); expect(settled).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1); expect(settled).toHaveBeenCalledOnce();
  } finally { vi.useRealTimers(); }
  expect(focus).toHaveBeenCalledTimes(2); client.stop();
});

it('restores the desk content after a saved rescue copy even when the desk revision and last writer did not change', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  let text = 'acknowledged';
  const apply = vi.fn(async () => {});
  client.register('one-material', { apply, snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes(text)) }) });
  await client.claim('one-material');
  client.changed('one-material'); await client.flush('one-material');
  const acknowledged = client.material('one-material')!;
  expect(acknowledged.lastContentWriter).toBe('a');
  await native.api('b').claim('one-material');
  text = 'rescued draft';
  client.changed('one-material'); await expect(client.flush('one-material')).rejects.toThrow('draft_conflict');
  expect(native.state().materials[0]).toMatchObject({ contentRevision: acknowledged.contentRevision, lastContentWriter: 'a' });
  expect(new TextDecoder().decode((await client.exportCurrent('one-material')).bytes)).toBe('rescued draft');
  client.exportSaved('one-material'); apply.mockClear();
  await client.claim('one-material');
  expect(apply).toHaveBeenCalledOnce();
  expect(new TextDecoder().decode((apply.mock.calls[0] as unknown as [{ bytes: Uint8Array }])[0].bytes)).toBe('acknowledged');
  expect(client.owns('one-material')).toBe(true); client.stop();
});

it('does not mark restored clean desk content unsaved after a saved rescue copy', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  let text = 'rescued draft';
  client.register('one-material', { apply: vi.fn(async () => { text = 'original'; }), readingState: vi.fn(),
    snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes(text)) }) });
  await client.claim('one-material');
  await native.api('b').claim('one-material');
  client.changed('one-material'); await expect(client.flush('one-material')).rejects.toThrow('draft_conflict');
  expect(native.state().materials[0].dirty).toBe(false);
  await client.exportCurrent('one-material'); client.exportSaved('one-material');
  await client.claim('one-material');
  const update = vi.mocked(api.updateContent); update.mockClear();
  client.changed('one-material', false); await client.flush('one-material');
  expect(update).not.toHaveBeenCalled(); expect(api.updateReadingState).toHaveBeenCalledOnce();
  expect(native.state().materials[0].dirty).toBe(false);
  client.stop();
});

it('keeps a rescued draft protected when input arrived after the exported version', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  let typeDuringExport = false;
  client.register('one-material', { apply: vi.fn(async () => {}), snapshot: async () => {
    if (typeDuringExport) { typeDuringExport = false; client.changed('one-material'); }
    return { name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('draft')) };
  } });
  await client.claim('one-material');
  await native.api('b').claim('one-material');
  client.changed('one-material'); await expect(client.flush('one-material')).rejects.toThrow('draft_conflict');
  typeDuringExport = true; await client.exportCurrent('one-material');
  client.exportSaved('one-material');
  expect(client.pending('one-material')).toBe(true);
  await expect(client.claim('one-material')).rejects.toThrow('draft_conflict'); client.stop();
});

it('drops reading-state-only changes on a lost claim instead of raising a draft conflict', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), report = vi.fn(), client = new WorkdeskClient(report);
  await client.start(api);
  const apply = vi.fn();
  client.register('one-material', { apply, readingState: vi.fn(), snapshot: vi.fn() });
  await client.claim('one-material');
  api.updateReadingState = vi.fn(async () => ({ status: 'failed' as const, error: 'stale_claim' }));
  client.changed('one-material', false); await client.flush('one-material');
  expect(api.updateReadingState).toHaveBeenCalledOnce(); expect(client.pending('one-material')).toBe(false);
  const remote = sampleMaterial({ bytes: textBytes('newer remote'), contentRevision: 2, editingOwner: 'b', lastContentWriter: 'b' });
  client.accept({ revision: 2, ownerRevision: 3, clientId: 'a', materials: [remote] });
  client.changed('one-material', false); await client.flushAll();
  expect(api.updateReadingState).toHaveBeenCalledOnce(); expect(api.updateContent).not.toHaveBeenCalled();
  await client.claim('one-material');
  expect(client.owns('one-material')).toBe(true); expect(report).not.toHaveBeenCalled(); client.stop();
});

it.each([null, 'a', 'b'])('exports acknowledged bytes from an unavailable editor only without another live owner (%s)', async owner => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  client.accept({ ...client.state, materials: [sampleMaterial({ editingOwner: owner })] });
  api.getState = vi.fn(async () => client.state);
  const snapshot = vi.fn(); client.register('one-material', { apply: vi.fn(), available: async () => false, snapshot });
  vi.mocked(api.claim).mockClear();
  if (owner === 'b') await expect(client.exportCurrent('one-material')).rejects.toThrow('editor-unavailable');
  else expect(new TextDecoder().decode((await client.exportCurrent('one-material')).bytes)).toBe('original');
  expect(api.claim).not.toHaveBeenCalled(); expect(snapshot).not.toHaveBeenCalled(); client.stop();
});
it('keeps a failed restore gated and retries it even when the native last writer is this view', async () => {
  const native = fakeNativeDesk([sampleMaterial({ lastContentWriter: 'a' })]), api = native.api('a');
  const client = new WorkdeskClient(vi.fn()); await client.start(api);
  const apply = vi.fn().mockRejectedValueOnce(Error('restore failed')).mockResolvedValue(undefined);
  client.register('one-material', { apply, snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('current')) }) });
  await expect(client.claim('one-material')).rejects.toThrow('restore failed');
  expect(client.owns('one-material')).toBe(false);
  await client.claim('one-material');
  expect(apply).toHaveBeenCalledTimes(2); expect(client.owns('one-material')).toBe(true);
  client.changed('one-material'); await client.flushAll();
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('current'); client.stop();
});

it('cancels focus and replay when input is revoked during asynchronous editor restoration', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  const restored = deferred<void>(), apply = vi.fn(() => restored.promise), focus = vi.fn();
  client.register('one-material', { apply, focus, snapshot: vi.fn() });
  const pending = replayMaterialGesture(client, 'one-material', [{ x: 100, y: 120 }]);
  const cancelled = expect(pending).rejects.toThrow('input_cancelled');
  await vi.waitFor(() => expect(apply).toHaveBeenCalledOnce());
  client.cancelInput(); restored.resolve(); await cancelled;
  expect(focus).not.toHaveBeenCalled(); expect(api.replayGesture).not.toHaveBeenCalled();
  expect(client.owns('one-material')).toBe(true); client.stop();
});

it('shares a pending passive claim but preserves a later explicit focus request before replay', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  const restored = deferred<void>(), apply = vi.fn(() => restored.promise), focus = vi.fn(async () => {});
  client.register('one-material', { apply, focus, snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('current')) }) });
  const exported = client.exportCurrent('one-material');
  await vi.waitFor(() => expect(apply).toHaveBeenCalledOnce());
  const gesture = replayMaterialGesture(client, 'one-material', [{ x: 100, y: 120 }], ['shift']);
  await Promise.resolve(); expect(focus).not.toHaveBeenCalled();
  restored.resolve(); await exported; await gesture;
  expect(api.claim).toHaveBeenCalledOnce(); expect(focus).toHaveBeenCalledOnce();
  expect(focus.mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(api.replayGesture!).mock.invocationCallOrder[0]);
  client.stop();
});
it('cancels late activation input and focus while retaining the current draft and allowing a new gesture', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  const delayed = deferred<Awaited<ReturnType<typeof api.claim>>>(), claim = api.claim.bind(api);
  api.claim = vi.fn(() => delayed.promise);
  await client.start(api);
  const apply = vi.fn(async (_record: unknown, _focus?: boolean) => {});
  client.register('one-material', { apply, snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('draft remains')) }) });
  const pending = replayMaterialGesture(client, 'one-material', [{ x: 110, y: 140 }]);
  const rejected = expect(pending).rejects.toThrow('input_cancelled');
  await vi.waitFor(() => expect(api.claim).toHaveBeenCalledOnce());
  client.cancelInput(); delayed.resolve(await claim('one-material')); await rejected;
  expect(apply.mock.calls.some(call => call.length > 1 && call[1] === true)).toBe(false);
  expect(api.replayGesture).not.toHaveBeenCalled();
  client.changed('one-material'); await client.flushAll();
  expect(new TextDecoder().decode(client.material('one-material')!.bytes)).toBe('draft remains');
  api.claim = claim;
  await replayMaterialGesture(client, 'one-material', [{ x: 115, y: 145 }]);
  expect(api.replayGesture).toHaveBeenCalledOnce(); client.stop();
});
it('hands off the latest pending draft between two clients before enabling the new owner', async () => {
  const native = fakeNativeDesk(), a = new WorkdeskClient(vi.fn()), b = new WorkdeskClient(vi.fn());
  await a.start(native.api('a')); await b.start(native.api('b'));
  let value = 'first';
  a.register('one-material', { apply: vi.fn(), snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes(value)) }) });
  const apply = vi.fn(async () => {});
  b.register('one-material', { apply, snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(0) }) });
  await a.claim('one-material'); value = 'latest unsaved'; a.changed('one-material');
  const material = await b.claim('one-material');
  expect(new TextDecoder().decode(material.bytes)).toBe('latest unsaved'); expect(material.dirty).toBe(true);
  expect(b.owns(material.id)).toBe(true); expect(a.owns(material.id)).toBe(false);
  expect(apply).toHaveBeenLastCalledWith(expect.objectContaining({ id: 'one-material', dirty: true }));
  a.stop(); b.stop();
});

it('serializes edits and does not let an independent layout acknowledgement overwrite content', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  const first = deferred<{ name: string; mime: string; bytes: Uint8Array }>();
  const snapshot = vi.fn().mockImplementationOnce(() => first.promise).mockResolvedValue({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('second')) });
  client.register('one-material', { snapshot, apply: vi.fn() }); await client.claim('one-material');
  client.changed('one-material'); client.changed('one-material');
  client.layout('one-material', { position: { x: 1200, y: 100 } }, true);
  first.resolve({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('first')) });
  await client.flushAll();
  expect(snapshot).toHaveBeenCalledTimes(2);
  expect(new TextDecoder().decode(client.material('one-material')!.bytes)).toBe('second');
  expect(client.material('one-material')!.position).toEqual({ x: 1200, y: 100 });
  expect(client.pending('one-material')).toBe(false); client.stop();
});

it('a failed checkpoint preserves pending input and can retry without leaving a running lock', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), report = vi.fn(), client = new WorkdeskClient(report);
  await client.start(api);
  const clear = vi.fn(); report.mockReturnValue(clear);
  const snapshot = vi.fn().mockRejectedValueOnce(Error('export failed')).mockResolvedValue({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('retained')) });
  client.register('one-material', { snapshot, apply: vi.fn() }); await client.claim('one-material');
  client.changed('one-material');
  await expect(client.flush('one-material')).rejects.toThrow('export failed');
  expect(report).toHaveBeenCalledOnce(); expect(clear).not.toHaveBeenCalled();
  expect(client.pending('one-material')).toBe(true);
  await client.flush('one-material');
  expect(clear).toHaveBeenCalledOnce();
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('retained');
  expect(client.pending('one-material')).toBe(false); client.stop();
});

it('a delayed claim must not overwrite layout accepted while it was awaiting the native reply', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  const response = deferred<Awaited<ReturnType<typeof api.claim>>>();
  api.claim = vi.fn(() => response.promise); await client.start(api);
  const pending = client.claim('one-material');
  await api.updateLayout('one-material', { position: { x: 1300, y: 400 } });
  response.resolve({ status: 'success', claimId: 'claim', material: sampleMaterial({ editingOwner: 'a' }) });
  await pending;
  expect(client.material('one-material')!.position).toEqual({ x: 1300, y: 400 });
  expect(client.material('one-material')!.layoutRevision).toBe(1); client.stop();
});

it('applies the merged newer content after a delayed claim and never rolls its writer revision backwards', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  const response = deferred<Awaited<ReturnType<typeof api.claim>>>();
  api.claim = vi.fn(() => response.promise); await client.start(api);
  const apply = vi.fn(async () => {}), content = sampleMaterial({ contentRevision: 2, bytes: textBytes('newer remote') });
  client.register(content.id, { apply, snapshot: async () => ({ name: content.name, mime: content.mime, bytes: new Uint8Array(textBytes('my edit')) }) });
  const pending = client.claim(content.id);
  client.accept({ ...native.state('a'), revision: 2, materials: [content] });
  response.resolve({ status: 'success', claimId: 'current-claim', material: sampleMaterial() });
  expect((await pending).contentRevision).toBe(2);
  expect(apply).toHaveBeenCalledWith(expect.objectContaining({ contentRevision: 2 }));
  api.updateContent = vi.fn(async () => ({ status: 'success' as const, material: { ...content, contentRevision: 3 },
    state: { ...native.state('a'), revision: 3, materials: [{ ...content, contentRevision: 3 }] } }));
  client.changed(content.id); await client.flush(content.id);
  expect(api.updateContent).toHaveBeenCalledWith(content.id, expect.objectContaining({ baseRevision: 2 })); client.stop();
});

it('ignores an old start result after StrictMode-style stop and restart', async () => {
  const native = fakeNativeDesk(), old = native.api('old'), current = native.api('current');
  const response = deferred<Awaited<ReturnType<typeof old.getState>>>(); old.getState = vi.fn(() => response.promise);
  const client = new WorkdeskClient(vi.fn()), pending = client.start(old);
  client.stop(); await client.start(current);
  response.resolve({ ...native.state('old'), revision: 99, materials: [] }); await pending;
  expect(client.state.clientId).toBe('current'); expect(client.state.materials).toHaveLength(1);
  expect(client.initialized).toBe(true); expect(client.error).toBeUndefined(); client.stop();
});

it('the first wheel waits for the previous owner checkpoint and replays the original wheel once', async () => {
  const native = fakeNativeDesk(), a = new WorkdeskClient(vi.fn()), b = new WorkdeskClient(vi.fn());
  const apiA = native.api('a'), apiB = native.api('b'); await a.start(apiA); await b.start(apiB);
  const retained = deferred<{ name: string; mime: string; bytes: Uint8Array }>();
  const snapshot = vi.fn(() => retained.promise);
  a.register('one-material', { apply: vi.fn(), snapshot }); b.register('one-material', { apply: vi.fn(), snapshot });
  await a.claim('one-material');
  a.changed('one-material');
  const wheel = { x: 120, y: 150, deltaX: 0, deltaY: -90, modifiers: ['shift'] };
  const replay = replayMaterialWheel(b, 'one-material', wheel);
  await vi.waitFor(() => expect(apiB.claim).toHaveBeenCalledOnce());
  expect(apiB.replayWheel).not.toHaveBeenCalled();
  retained.resolve({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('current')) });
  await replay;
  expect(b.owns('one-material')).toBe(true); expect(a.owns('one-material')).toBe(false);
  expect(apiB.replayWheel).toHaveBeenCalledExactlyOnceWith('one-material', wheel);
  expect(b.editors.get('one-material')!.apply).toHaveBeenCalledWith(expect.anything());
  expect(b.editors.get('one-material')!.apply).not.toHaveBeenCalledWith(expect.anything(), true);
  a.stop(); b.stop();
});

it('reports a resolved native replay failure instead of silently dropping the first wheel', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  api.replayWheel = vi.fn(async () => ({ status: 'failed', error: 'gesture_outside_material' }));
  await client.start(api);
  await expect(replayMaterialWheel(client, 'one-material', { x: 100, y: 120, deltaX: 0, deltaY: -60, modifiers: [] })).rejects.toThrow('gesture_outside_material');
  client.stop();
});

it('preserves first-gesture keyboard modifiers and keeps omitted modifiers compatible', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  await client.start(api);
  const points = [{ x: 110, y: 140 }, { x: 190, y: 140 }];
  await replayMaterialGesture(client, 'one-material', points, ['shift', 'control', 'alt', 'meta']);
  expect(api.replayGesture).toHaveBeenLastCalledWith('one-material', { points, button: 'left', modifiers: ['shift', 'control', 'alt', 'meta'], clickCount: 1 });
  await replayMaterialGesture(client, 'one-material', points);
  expect(api.replayGesture).toHaveBeenLastCalledWith('one-material', { points, button: 'left', modifiers: [], clickCount: 1 }); client.stop();
});

it('restores the editor selection for an explicit first gesture before replay, without focusing a passive claim', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  const restored = deferred<void>(), apply = vi.fn(async () => {}), focus = vi.fn(async () => { await restored.promise; });
  await client.start(api);
  client.register('one-material', { apply, focus, snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('original')) }) });
  await client.claim('one-material');
  expect(apply).toHaveBeenLastCalledWith(expect.objectContaining({ id: 'one-material' }));
  const other = native.api('other'); await other.claim('one-material');
  const replay = replayMaterialGesture(client, 'one-material', [{ x: 110, y: 140 }], ['shift']);
  await vi.waitFor(() => expect(focus).toHaveBeenCalledOnce());
  expect(api.replayGesture).not.toHaveBeenCalled(); restored.resolve(); await replay;
  expect(api.replayGesture).toHaveBeenCalledOnce(); client.stop();
});

it('exports the current owner editor draft when workdesk retention fails, keeping it pending', async () => {
  const native = fakeNativeDesk(), api = native.api('a'), client = new WorkdeskClient(vi.fn());
  api.updateContent = vi.fn().mockRejectedValue(Error('ENOSPC'));
  await client.start(api);
  client.register('one-material', { apply: vi.fn(), snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('live rescue draft')) }) });
  await client.claim('one-material'); client.changed('one-material');
  await expect(client.flush('one-material')).rejects.toThrow('ENOSPC');
  vi.mocked(api.claim).mockClear();
  const exported = await client.exportCurrent('one-material');
  expect(new TextDecoder().decode(exported.bytes)).toBe('live rescue draft');
  expect(api.claim).not.toHaveBeenCalled(); expect(client.pending('one-material')).toBe(true);
  expect(new TextDecoder().decode(native.state().materials[0].bytes)).toBe('original'); client.stop();
});

it('a passive export must hand off the previous owner current draft and reject a failed checkpoint', async () => {
  const native = fakeNativeDesk(), apiA = native.api('a'), apiB = native.api('b');
  const a = new WorkdeskClient(vi.fn()), b = new WorkdeskClient(vi.fn()); await a.start(apiA); await b.start(apiB);
  let bText = 'stale passive bytes';
  a.register('one-material', { apply: vi.fn(), snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('latest owner')) }) });
  const snapshotB = vi.fn(async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes(bText)) }));
  b.register('one-material', { apply: async material => { bText = new TextDecoder().decode(material.bytes); }, snapshot: snapshotB });
  await a.claim('one-material'); a.changed('one-material');
  expect(new TextDecoder().decode((await b.exportCurrent('one-material')).bytes)).toBe('latest owner');
  await a.claim('one-material'); apiA.updateContent = vi.fn().mockRejectedValue(Error('ENOSPC'));
  a.changed('one-material'); await expect(a.flush('one-material')).rejects.toThrow('ENOSPC');
  snapshotB.mockClear();
  await expect(b.exportCurrent('one-material')).rejects.toThrow('ENOSPC');
  expect(snapshotB).not.toHaveBeenCalled(); expect(a.owns('one-material')).toBe(true); a.stop(); b.stop();
});

it('keeps activation pending and serializes a second gesture until the first transport acknowledges', async () => {
  const native = fakeNativeDesk(), client = new WorkdeskClient(vi.fn()), api = native.api('a'); await client.start(api);
  client.register('one-material', { snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array() }), apply: vi.fn() });
  const first = deferred<void>(), trace: number[] = [];
  const a = client.activate('one-material', async () => { trace.push(1); await first.promise; });
  const b = client.activate('one-material', async () => { trace.push(2); });
  await vi.waitFor(() => expect(trace).toEqual([1])); expect(client.activating('one-material')).toBe(true);
  first.resolve(); await a; await b; expect(trace).toEqual([1, 2]); expect(client.activating('one-material')).toBe(false); client.stop();
});

it('does not invoke a queued activation on a replaced view connection', async () => {
  const native = fakeNativeDesk(), client = new WorkdeskClient(vi.fn()); await client.start(native.api('a'));
  const action = vi.fn(async () => {}), pending = client.activate('one-material', action); client.stop();
  await expect(pending).rejects.toThrow('stale_claim'); expect(action).not.toHaveBeenCalled();
});
