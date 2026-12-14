import { vi } from 'vitest';
import type { CanvasDesk, CanvasDeskState, CanvasMaterial } from './contracts';

export const textBytes = (text: string) => new TextEncoder().encode(text).slice().buffer;
export function sampleMaterial(patch: Partial<CanvasMaterial> = {}): CanvasMaterial {
  return { id: 'one-material', name: 'note.txt', mime: 'text/plain', kind: 'text', bytes: textBytes('original'),
    position: { x: 80, y: 72 }, width: 520, height: 400, contentRevision: 0, layoutRevision: 0, dirty: false, ...patch };
}
export function fakeNativeDesk(initial = [sampleMaterial()], view?: CanvasDeskState['view']) {
  let revision = 0, ownerRevision = 0, sequence = 0;
  let materials = initial;
  const clients = new Map<string, { listeners: Set<(state: CanvasDeskState) => void>; checkpoint?: (request: { id?: string; reason?: string }) => Promise<void> }>();
  const owners = new Map<string, { client: string; claimId: string }>();
  const clone = (material: CanvasMaterial) => ({ ...material, bytes: material.bytes.slice(0), position: { ...material.position },
    editorState: material.editorState === undefined ? undefined : JSON.parse(JSON.stringify(material.editorState)),
    editingOwner: owners.get(material.id)?.client || null });
  const state = (clientId = 'inspect'): CanvasDeskState => ({ revision, ownerRevision, clientId, ...(view ? { view } : {}), materials: materials.map(clone) });
  const publish = () => { for (const [id, client] of clients) for (const fn of client.listeners) fn(state(id)); };
  const add = (material: CanvasMaterial) => { materials = [...materials, material]; revision++; publish(); };
  function api(clientId: string): CanvasDesk {
    const client = { listeners: new Set<(value: CanvasDeskState) => void>(), checkpoint: undefined as ((request: { id?: string; reason?: string }) => Promise<void>) | undefined };
    clients.set(clientId, client);
    return {
      getState: vi.fn(async () => state(clientId)),
      subscribe: fn => { client.listeners.add(fn); return () => { client.listeners.delete(fn); }; },
      onCheckpoint: fn => { client.checkpoint = fn; return () => { client.checkpoint = undefined; }; },
      create: vi.fn(async (content, options) => {
        const material = sampleMaterial({ id: 'created-' + ++sequence, name: content.name, mime: content.mime,
          bytes: content.bytes.slice().buffer, position: options?.point || { x: 80, y: 72 },
          kind: content.mime?.includes('wordprocessing') ? 'word' : 'text' });
        add(material); return { status: 'success' as const, state: state(clientId), material: clone(material) };
      }),
      claim: vi.fn(async id => {
        const previous = owners.get(id);
        if (previous && previous.client !== clientId) await clients.get(previous.client)?.checkpoint?.({ id, reason: 'claim' });
        const claimId = previous?.client === clientId ? previous.claimId : 'claim-' + ++sequence;
        owners.set(id, { client: clientId, claimId }); ownerRevision++; publish();
        return { status: 'success' as const, claimId, material: clone(materials.find(material => material.id === id)!) };
      }),
      updateReadingState: vi.fn(async (id, patch) => {
        const owner = owners.get(id), material = materials.find(item => item.id === id)!;
        if (!owner || owner.client !== clientId || owner.claimId !== patch.claimId) return { status: 'failed' as const, error: 'stale_claim' };
        if (material.contentRevision !== patch.baseRevision) return { status: 'failed' as const, error: 'content_conflict' };
        material.editorState = patch.editorState;
        revision++; publish(); return { status: 'success' as const, state: state(clientId), material: clone(material) };
      }),
      updateContent: vi.fn(async (id, content) => {
        const owner = owners.get(id), material = materials.find(item => item.id === id)!;
        if (!owner || owner.client !== clientId || owner.claimId !== content.claimId) return { status: 'failed' as const, error: 'stale_claim' };
        if (material.contentRevision !== content.baseRevision) return { status: 'failed' as const, error: 'content_conflict' };
        Object.assign(material, { bytes: content.bytes.slice().buffer, mime: content.mime || material.mime,
          dirty: content.dirty, editorState: content.editorState, lastContentWriter: clientId, contentRevision: material.contentRevision + 1 });
        revision++; publish(); return { status: 'success' as const, state: state(clientId), material: clone(material) };
      }),
      updateLayout: vi.fn(async (id, layout) => {
        const material = materials.find(item => item.id === id)!;
        if (layout.baseRevision !== undefined && layout.baseRevision !== material.layoutRevision)
          return { status: 'failed' as const, error: 'layout_conflict' };
        const { baseRevision: _base, ...patch } = layout;
        Object.assign(material, patch, { layoutRevision: material.layoutRevision + 1 }); revision++; publish();
        return { status: 'success' as const, state: state(clientId), material: clone(material) };
      }),
      replayGesture: vi.fn(async () => ({ status: 'success' })), replayWheel: vi.fn(async () => ({ status: 'success' })),
    };
  }
  return { api, state, add, publish, checkpoint: (id: string, material = initial[0].id) => clients.get(id)?.checkpoint?.({ id: material }) };
}
