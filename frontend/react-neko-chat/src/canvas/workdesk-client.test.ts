import { expect, it, vi } from 'vitest';
import { replayMaterialGesture, replayMaterialWheel } from './material-input';
import { WorkdeskClient } from './workdesk-client';
import { fakeNativeDesk, sampleMaterial, textBytes } from './workdesk.test-support';

function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { promise, resolve }; }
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
  const snapshot = vi.fn().mockRejectedValueOnce(Error('export failed')).mockResolvedValue({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('retained')) });
  client.register('one-material', { snapshot, apply: vi.fn() }); await client.claim('one-material');
  client.changed('one-material');
  await expect(client.flush('one-material')).rejects.toThrow('export failed');
  expect(client.pending('one-material')).toBe(true);
  await client.flush('one-material');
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
  const snapshot = async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('current')) });
  a.register('one-material', { apply: vi.fn(), snapshot }); b.register('one-material', { apply: vi.fn(), snapshot });
  await a.claim('one-material');
  const wheel = { x: 120, y: 150, deltaX: 0, deltaY: -90, modifiers: ['shift'] };
  await replayMaterialWheel(b, 'one-material', wheel);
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
  const restored = deferred<void>(), apply = vi.fn(async (_material, focus?: boolean) => { if (focus) await restored.promise; });
  await client.start(api);
  client.register('one-material', { apply, snapshot: async () => ({ name: 'note.txt', mime: 'text/plain', bytes: new Uint8Array(textBytes('original')) }) });
  await client.claim('one-material');
  expect(apply).toHaveBeenLastCalledWith(expect.objectContaining({ id: 'one-material' }));
  const other = native.api('other'); await other.claim('one-material');
  const replay = replayMaterialGesture(client, 'one-material', [{ x: 110, y: 140 }], ['shift']);
  await vi.waitFor(() => expect(apply).toHaveBeenLastCalledWith(expect.objectContaining({ id: 'one-material' }), true));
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
