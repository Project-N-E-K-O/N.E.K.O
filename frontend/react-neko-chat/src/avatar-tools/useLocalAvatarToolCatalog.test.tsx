import { afterEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { ACTIVE_AVATAR_TOOLS_STORAGE_KEY } from './selection';
import { useLocalAvatarToolCatalog } from './useLocalAvatarToolCatalog';
import type { LocalAvatarToolImageInteractions } from './local/localTools';

const V3_INTERACTIONS = {
  initialImagePosition: { x: 20, y: 40 },
  initialLinks: [{ to: 'ix-click' as const, sourceSide: 'right' as const, targetSide: 'left' as const }],
  items: [{
    id: 'ix-click' as const,
    name: '',
    trigger: { kind: 'mouse-click' as const },
    actions: { press: { kind: 'keep' as const }, release: { kind: 'keep' as const } },
    editorPosition: { x: 320, y: 40 },
  }],
  links: [{
    from: 'ix-click' as const,
    to: 'ix-click' as const,
    sourceSide: 'right' as const,
    targetSide: 'right' as const,
  }],
};

describe('useLocalAvatarToolCatalog failure handling', () => {
  afterEach(() => {
    window.localStorage.removeItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY);
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    vi.unstubAllGlobals();
  });

  it('keeps the previous snapshot and persisted local slot when GET fails', async () => {
    const stored = '["local-12345678-1234-4123-8123-123456789abc"]';
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY, stored);
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));

    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));

    expect(result.current.authoritativeLoaded).toBe(false);
    expect(result.current.registry.items.map(item => item.id)).toEqual(['lollipop', 'fist', 'hammer', 'rps']);
    expect(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY)).toBe(stored);
  });

  it('retries when the surface becomes active after an initial failure', async () => {
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        items: [],
        limits: LIMITS,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.refreshFailed).toBe(true));

    act(() => window.dispatchEvent(new Event('focus')));
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));
    expect(result.current.refreshFailed).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('updates editor limits from the detail response instead of keeping a guessed value', async () => {
    const nextLimits = { ...LIMITS, maxImages: 9, maxInteractions: 7 };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        limits: nextLimits,
        detail: {
          id: 'local-12345678-1234-4123-8123-123456789abc',
          recordVersion: 2, revision: '2-100',
          name: 'Feather',
          changeMode: 'press-swap',
          defaultImage: { resource: 'default.png', url: '/default.png?v=1' },
          changeItems: [{
            resource: 'change-000.png',
            url: '/change-000.png?v=1',
            meaning: 'Touch',
          }],
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));
    await act(async () => {
      await result.current.detail('local-12345678-1234-4123-8123-123456789abc');
    });

    expect(result.current.limits).toEqual(nextLimits);
  });

  it('skips one definition that fails validation without dropping valid local tools', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ok: true,
      items: [
        {
          id: 'local-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
          recordVersion: 2, revision: '2-100',
          name: 'Unsafe',
          changeMode: 'press-swap',
          defaultUrl: 'https://example.com/default.png',
          changeUrls: ['/change-000.png'],
        },
        {
          id: 'local-12345678-1234-4123-8123-123456789abc',
          recordVersion: 2, revision: '2-101',
          name: 'Feather',
          changeMode: 'press-swap',
          defaultUrl: '/default.png?v=1',
          changeUrls: ['/change-000.png?v=1'],
        },
      ],
      limits: LIMITS,
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));

    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    expect(result.current.registry.items.map(item => item.id)).toEqual([
      'lollipop',
      'fist',
      'hammer',
      'rps',
      'local-12345678-1234-4123-8123-123456789abc',
    ]);
  });

  it('keeps a successful POST successful and publishes its item when the following GET fails', async () => {
    const createdItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc' as const,
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        items: [],
        limits: LIMITS,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, item: createdItem }), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockRejectedValueOnce(new Error('refresh offline'));
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    await act(async () => {
      await expect(result.current.create({
        toolId: createdItem.id,
        name: 'Feather',
        changeMode: 'press-swap',
        defaultImage: new File(['default'], 'default.png', { type: 'image/png' }),
        changeItems: [{
          image: new File(['pressed'], 'pressed.png', { type: 'image/png' }),
          meaning: 'A gentle touch',
        }],
      })).resolves.toBeUndefined();
    });

    expect(result.current.registry.items.map(item => item.id)).toContain(createdItem.id);
    expect(result.current.refreshFailed).toBe(true);
  });

  it('keeps other v3 runtime definitions published when a successful mutation refresh fails', async () => {
    const existingV3Item = {
      recordVersion: 3,
      id: 'local-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      revision: '3-100',
      name: 'Existing flow',
      initialImageUrl: '/existing.png?v=1',
      runtime: {
        images: [{ id: 'img-initial', url: '/existing.png?v=1', hasMeaning: false }],
        initialImageId: 'img-initial',
        initialInteractionIds: ['ix-click'],
        interactions: [{
          id: 'ix-click',
          trigger: { kind: 'mouse-click' },
          actions: { press: { kind: 'keep' }, release: { kind: 'keep' } },
        }],
        links: [{ from: 'ix-click', to: 'ix-click' }],
      },
    };
    const createdItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        items: [existingV3Item],
        limits: LIMITS,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, item: createdItem }), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockRejectedValueOnce(new Error('refresh offline'));
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(existingV3Item.id as `local-${string}`)).toBe(true));

    await act(async () => {
      await result.current.create({
        toolId: createdItem.id as `local-${string}`,
        name: createdItem.name,
        changeMode: 'press-swap',
        defaultImage: new File(['default'], 'default.png', { type: 'image/png' }),
        changeItems: [{
          image: new File(['pressed'], 'pressed.png', { type: 'image/png' }),
          meaning: 'A gentle touch',
        }],
      });
    });

    expect(result.current.registry.has(existingV3Item.id as `local-${string}`)).toBe(true);
    expect(result.current.registry.has(createdItem.id as `local-${string}`)).toBe(true);
    expect(result.current.refreshFailed).toBe(true);
  });

  it('treats a lost POST response as successful when the authoritative refresh contains its stable id', async () => {
    const createdItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc' as const,
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockRejectedValueOnce(new TypeError('connection reset'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [createdItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, item: createdItem }), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    await act(async () => {
      await expect(result.current.create({
        toolId: createdItem.id,
        name: 'Feather',
        changeMode: 'press-swap',
        defaultImage: new File(['default'], 'default.png', { type: 'image/png' }),
        changeItems: [{
          image: new File(['pressed'], 'pressed.png', { type: 'image/png' }),
          meaning: 'A gentle touch',
        }],
      })).resolves.toBeUndefined();
    });

    expect(result.current.registry.has(createdItem.id)).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(fetchMock.mock.calls[3]?.[1]).toMatchObject({ method: 'POST' });
  });

  it('keeps creation uncertain when the stable id belongs to different content', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const existingItem = {
      id: toolId,
      recordVersion: 2, revision: '2-100',
      name: 'Old feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=old',
      changeUrls: ['/change-000.png?v=old'],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockRejectedValueOnce(new TypeError('connection reset'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [existingItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: false,
        error_code: 'tool_id_conflict',
      }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    await act(async () => {
      await expect(result.current.create({
        toolId,
        name: 'Changed feather',
        changeMode: 'press-swap',
        defaultImage: new File(['changed'], 'default.png', { type: 'image/png' }),
        changeItems: [{
          image: new File(['changed'], 'pressed.png', { type: 'image/png' }),
          meaning: 'A different touch',
        }],
      })).rejects.toMatchObject({ message: 'tool_id_conflict' });
    });

    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it('does not treat a mismatched stable-id creation conflict as a lost response', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: false,
        error_code: 'tool_id_conflict',
      }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    await act(async () => {
      await expect(result.current.create({
        toolId,
        name: 'Changed feather',
        changeMode: 'press-swap',
        defaultImage: new File(['changed'], 'default.png', { type: 'image/png' }),
        changeItems: [{
          image: new File(['changed'], 'pressed.png', { type: 'image/png' }),
          meaning: 'A different touch',
        }],
      })).rejects.toMatchObject({ message: 'tool_id_conflict' });
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('replaces the same registry id immediately after PUT when the follow-up GET fails', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      id: toolId,
      recordVersion: 2, revision: '2-200',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const updatedItem = {
      ...oldItem,
      revision: '2-300',
      name: 'Soft Feather',
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [oldItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, item: updatedItem }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockRejectedValueOnce(new Error('refresh offline'));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(toolId)).toBe(true));

    await act(async () => {
      await result.current.update(toolId, {
        baseRevision: '2-200',
        name: 'Soft Feather',
        changeMode: 'press-swap',
        defaultImage: { resource: 'default.png' },
        changeItems: [{ resource: 'change-000.png', meaning: 'A gentle touch' }],
      });
    });

    const definition = result.current.registry.getRegistration(toolId).definition;
    expect(definition?.label).toEqual({ kind: 'literal', value: 'Soft Feather' });
    expect(definition?.visual.variants.primary.iconImagePath).toBe('/default.png?v=1');
    expect(result.current.refreshFailed).toBe(true);
  });

  it('treats a lost PUT response as successful only when the authoritative revision and fields changed', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      id: toolId,
      recordVersion: 2, revision: '2-200',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const updatedItem = {
      ...oldItem,
      revision: '2-300',
      name: 'Soft Feather',
    };
    const listResponse = (items: unknown[]) => new Response(JSON.stringify({ ok: true, items, limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(listResponse([oldItem]))
      .mockRejectedValueOnce(new TypeError('connection reset'))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        limits: LIMITS,
        detail: {
          id: toolId,
          recordVersion: 2, revision: '2-300',
          name: 'Soft Feather',
          changeMode: 'press-swap',
          defaultImage: { resource: 'default.png', url: updatedItem.defaultUrl },
          changeItems: [{
            resource: 'change-000.png',
            url: updatedItem.changeUrls[0],
            meaning: 'A gentle touch',
          }],
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(listResponse([updatedItem]));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(toolId)).toBe(true));

    await act(async () => {
      await expect(result.current.update(toolId, {
        baseRevision: '2-200',
        name: 'Soft Feather',
        changeMode: 'press-swap',
        defaultImage: { resource: 'default.png', url: oldItem.defaultUrl },
        changeItems: [{ resource: 'change-000.png', url: oldItem.changeUrls[0], meaning: 'A gentle touch' }],
      })).resolves.toBeUndefined();
    });

    expect(result.current.registry.getRegistration(toolId).definition.label).toEqual({
      kind: 'literal',
      value: 'Soft Feather',
    });
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it('keeps a newer catalog revision published after confirming a lost PUT', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      id: toolId,
      recordVersion: 2, revision: '2-200',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=old',
      changeUrls: ['/change-000.png?v=old'],
    };
    const submittedItem = {
      ...oldItem,
      revision: '2-300',
      name: 'Soft Feather',
    };
    const newestItem = {
      ...submittedItem,
      revision: '2-400',
      name: 'Newest feather',
      defaultUrl: '/default.png?v=newest',
      changeUrls: ['/change-000.png?v=newest'],
    };
    const listResponse = (items: unknown[]) => new Response(JSON.stringify({ ok: true, items, limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(listResponse([oldItem]))
      .mockRejectedValueOnce(new TypeError('connection reset'))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        limits: LIMITS,
        detail: {
          id: toolId,
          recordVersion: 2, revision: submittedItem.revision,
          name: submittedItem.name,
          changeMode: 'press-swap',
          defaultImage: { resource: 'default.png', url: submittedItem.defaultUrl },
          changeItems: [{
            resource: 'change-000.png',
            url: submittedItem.changeUrls[0],
            meaning: 'A gentle touch',
          }],
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(listResponse([newestItem]));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(toolId)).toBe(true));

    await act(async () => {
      await expect(result.current.update(toolId, {
        baseRevision: oldItem.revision,
        name: submittedItem.name,
        changeMode: 'press-swap',
        defaultImage: { resource: 'default.png', url: oldItem.defaultUrl },
        changeItems: [{
          resource: 'change-000.png',
          url: oldItem.changeUrls[0],
          meaning: 'A gentle touch',
        }],
      })).resolves.toBeUndefined();
    });

    const definition = result.current.registry.getRegistration(toolId).definition;
    expect(definition.label).toEqual({ kind: 'literal', value: 'Newest feather' });
    expect(definition.visual.variants.primary.iconImagePath).toBe(newestItem.defaultUrl);
  });

  it('does not infer a lost retained-resource PUT succeeded when an asset changed elsewhere', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      id: toolId,
      recordVersion: 2, revision: '2-200',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=old-default',
      changeUrls: ['/change-000.png?v=old-change'],
    };
    const listResponse = (items: unknown[]) => new Response(JSON.stringify({ ok: true, items, limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(listResponse([oldItem]))
      .mockRejectedValueOnce(new TypeError('connection reset'))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        limits: LIMITS,
        detail: {
          id: toolId,
          recordVersion: 2, revision: '2-300',
          name: 'Soft Feather',
          changeMode: 'press-swap',
          defaultImage: { resource: 'default.png', url: oldItem.defaultUrl },
          changeItems: [{
            resource: 'change-000.png',
            url: '/change-000.png?v=changed-elsewhere',
            meaning: 'A gentle touch',
          }],
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(listResponse([oldItem]));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(toolId)).toBe(true));

    await act(async () => {
      await expect(result.current.update(toolId, {
        baseRevision: '2-200',
        name: 'Soft Feather',
        changeMode: 'press-swap',
        defaultImage: { resource: 'default.png', url: oldItem.defaultUrl },
        changeItems: [{
          resource: 'change-000.png',
          url: oldItem.changeUrls[0],
          meaning: 'A gentle touch',
        }],
      })).rejects.toThrow('connection reset');
    });
  });

  it('returns the latest detail after refreshing an edit revision conflict', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      id: toolId,
      recordVersion: 2, revision: '2-200',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const conflictDetail = {
      id: toolId,
      recordVersion: 2, revision: '2-300',
      name: 'Changed elsewhere',
      changeMode: 'press-swap',
      defaultImage: { resource: 'default.png', url: '/default.png?v=2' },
      changeItems: [{
        resource: 'change-000.png',
        url: '/change-000.png?v=2',
        meaning: 'Changed elsewhere',
      }],
    };
    const latestDetail = {
      ...conflictDetail,
      revision: '2-400',
      name: 'Changed again',
      defaultImage: { resource: 'default.png', url: '/default.png?v=3' },
      changeItems: [{
        resource: 'change-000.png',
        url: '/change-000.png?v=3',
        meaning: 'Changed again',
      }],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [oldItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ error_code: 'tool_revision_conflict' }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, detail: conflictDetail, limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [{
        ...oldItem,
        revision: latestDetail.revision,
        name: latestDetail.name,
        defaultUrl: latestDetail.defaultImage.url,
        changeUrls: latestDetail.changeItems.map(item => item.url),
      }], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, detail: latestDetail, limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(toolId)).toBe(true));

    await act(async () => {
      await expect(result.current.update(toolId, {
        baseRevision: '2-200',
        name: 'My pending change',
        changeMode: 'press-swap',
        defaultImage: { resource: 'default.png' },
        changeItems: [{ resource: 'change-000.png', meaning: 'My pending change' }],
      })).rejects.toMatchObject({ currentDetail: latestDetail });
    });
  });

  it('never turns an explicit v3 revision conflict into a successful save guess', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      recordVersion: 3,
      id: toolId,
      revision: '3-100',
      name: 'Flow',
      initialImageUrl: '/image-000.png?v=same',
    };
    const conflictDetail = {
      recordVersion: 3,
      id: toolId,
      revision: '3-200',
      name: 'Flow',
      images: [{
        id: 'img-one',
        name: '',
        resource: 'image-000.png',
        url: '/image-000.png?v=same',
        meaning: '',
      }],
      initialImageId: 'img-one',
      imageInteractions: V3_INTERACTIONS,
    };
    const listResponse = () => new Response(JSON.stringify({
      ok: true,
      items: [{ ...oldItem, revision: conflictDetail.revision }],
      limits: LIMITS,
    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    const detailResponse = () => new Response(JSON.stringify({
      ok: true,
      detail: conflictDetail,
      limits: LIMITS,
    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [oldItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ error_code: 'tool_revision_conflict' }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(detailResponse())
      .mockResolvedValueOnce(listResponse())
      .mockResolvedValueOnce(detailResponse());
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    await act(async () => {
      await expect(result.current.update(toolId, {
        recordVersion: 3,
        baseRevision: oldItem.revision,
        name: 'Flow',
        images: [{
          id: 'img-one',
          name: '',
          image: { resource: 'image-000.png', url: '/image-000.png?v=same' },
          meaning: '',
        }],
        initialImageId: 'img-one',
        imageInteractions: V3_INTERACTIONS,
      })).rejects.toMatchObject({ message: 'tool_revision_conflict' });
    });
  });

  it.each(['lost', 'malformed', 'node-content', 'link-content', 'array-order', 'unknown-field'])(
    'compares uncertain v3 PUT graph fields semantically: %s', async (scenario) => {
      const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
      const graph: LocalAvatarToolImageInteractions = {
        ...V3_INTERACTIONS,
        items: [...V3_INTERACTIONS.items.map(item => ({ ...item })), {
          id: 'ix-delay', name: 'Wait', trigger: { kind: 'after', delayMs: 500 },
          actions: { complete: { kind: 'keep' } }, editorPosition: { x: 600, y: 40 },
        }],
        links: [
          { from: 'ix-click', to: 'ix-delay', sourceSide: 'right', targetSide: 'left' },
          { from: 'ix-delay', to: 'ix-click', sourceSide: 'right', targetSide: 'right' },
        ],
      };
      // Same graph, deliberately constructed in a different object-key order.
      const submittedGraph: LocalAvatarToolImageInteractions = {
        links: graph.links.map(link => ({ targetSide: link.targetSide, sourceSide: link.sourceSide, to: link.to, from: link.from })),
        items: graph.items.map(item => ({
          editorPosition: { y: item.editorPosition.y, x: item.editorPosition.x },
          actions: 'press' in item.actions
            ? { release: item.actions.release, press: item.actions.press } : item.actions,
          trigger: item.trigger, name: item.name, id: item.id,
        })),
        initialLinks: graph.initialLinks.map(link => ({ targetSide: link.targetSide, sourceSide: link.sourceSide, to: link.to })),
        initialImagePosition: { y: 40, x: 20 },
      };
      if (scenario === 'node-content') submittedGraph.items[1].name = 'Changed';
      if (scenario === 'link-content') submittedGraph.links[0].sourceSide = 'bottom';
      if (scenario === 'array-order') submittedGraph.items.reverse();
      if (scenario === 'unknown-field') Object.assign(graph.items[0], { unexpected: true });
      const oldItem = { recordVersion: 3, id: toolId, revision: '3-100', name: 'Flow', initialImageUrl: '/image-000.png?v=old' };
      const updatedItem = { ...oldItem, revision: '3-200' };
      const response = (body: unknown) => new Response(JSON.stringify(body), {
        status: 200, headers: { 'Content-Type': 'application/json' },
      });
      const fetchMock = vi.fn().mockResolvedValueOnce(response({ ok: true, items: [oldItem], limits: LIMITS }));
      if (scenario === 'malformed') fetchMock.mockResolvedValueOnce(response({ ok: true, item: null }));
      else fetchMock.mockRejectedValueOnce(new TypeError('connection reset'));
      fetchMock.mockResolvedValueOnce(response({ ok: true, limits: LIMITS, detail: {
        recordVersion: 3, id: toolId, revision: '3-200', name: 'Flow',
        images: [{ id: 'img-one', name: '', resource: 'image-000.png', url: oldItem.initialImageUrl, meaning: '' }],
        initialImageId: 'img-one', imageInteractions: graph,
      } })).mockResolvedValueOnce(response({ ok: true, items: [updatedItem], limits: LIMITS }));
      vi.stubGlobal('fetch', fetchMock);
      const { result } = renderHook(() => useLocalAvatarToolCatalog());
      await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));
      await act(async () => {
        const update = result.current.update(toolId, {
          recordVersion: 3, baseRevision: '3-100', name: 'Flow', initialImageId: 'img-one',
          images: [{ id: 'img-one', name: '', meaning: '', image: { resource: 'image-000.png', url: oldItem.initialImageUrl } }],
          imageInteractions: submittedGraph,
        });
        if (scenario === 'lost' || scenario === 'malformed') await expect(update).resolves.toBeUndefined();
        else await expect(update).rejects.toThrow('connection reset');
      });
      expect(fetchMock).toHaveBeenCalledTimes(4);
    },
  );

  it('does not confirm a lost v3 update when retained resource content changed', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      recordVersion: 3,
      id: toolId,
      revision: '3-100',
      name: 'Flow',
      initialImageUrl: '/image-000.png?v=old',
    };
    const changedDetail = {
      recordVersion: 3,
      id: toolId,
      revision: '3-200',
      name: 'Flow',
      images: [{
        id: 'img-one',
        name: '',
        resource: 'image-000.png',
        url: '/image-000.png?v=changed-elsewhere',
        meaning: '',
      }],
      initialImageId: 'img-one',
      imageInteractions: V3_INTERACTIONS,
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [oldItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockRejectedValueOnce(new TypeError('connection reset'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, detail: changedDetail, limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        items: [{ ...oldItem, revision: changedDetail.revision, initialImageUrl: changedDetail.images[0].url }],
        limits: LIMITS,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    await act(async () => {
      await expect(result.current.update(toolId, {
        recordVersion: 3,
        baseRevision: oldItem.revision,
        name: 'Flow',
        images: [{
          id: 'img-one',
          name: '',
          image: { resource: 'image-000.png', url: '/image-000.png?v=old' },
          meaning: '',
        }],
        initialImageId: 'img-one',
        imageInteractions: V3_INTERACTIONS,
      })).rejects.toThrow('connection reset');
    });
  });

  it('does not reconcile a definite v3 validation failure as an uncertain result', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      recordVersion: 3,
      id: toolId,
      revision: '3-100',
      name: 'Flow',
      initialImageUrl: '/image-000.png?v=old',
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [oldItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ error_code: 'manifest_invalid' }), {
        status: 400,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    await act(async () => {
      await expect(result.current.update(toolId, {
        recordVersion: 3,
        baseRevision: oldItem.revision,
        name: 'Flow',
        images: [{
          id: 'img-one',
          name: '',
          image: { resource: 'image-000.png', url: '/image-000.png?v=old' },
          meaning: '',
        }],
        initialImageId: 'img-one',
        imageInteractions: V3_INTERACTIONS,
      })).rejects.toMatchObject({ message: 'manifest_invalid' });
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('does not infer a lost replacement-file PUT succeeded from matching text fields', async () => {
    const toolId = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const oldItem = {
      id: toolId,
      recordVersion: 2, revision: '2-200',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const listResponse = new Response(JSON.stringify({ ok: true, items: [oldItem], limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(listResponse)
      .mockRejectedValueOnce(new TypeError('connection reset'))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true,
        limits: LIMITS,
        detail: {
          id: toolId,
          recordVersion: 2, revision: '2-300',
          name: 'Soft Feather',
          changeMode: 'press-swap',
          defaultImage: { resource: 'default.png', url: '/default.png?v=2' },
          changeItems: [{
            resource: 'change-000.png',
            url: '/change-000.png?v=2',
            meaning: 'A gentle touch',
          }],
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [oldItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(toolId)).toBe(true));

    await act(async () => {
      await expect(result.current.update(toolId, {
        baseRevision: '2-200',
        name: 'Soft Feather',
        changeMode: 'press-swap',
        defaultImage: { resource: 'default.png' },
        changeItems: [{
          file: new File(['replacement'], 'replacement.png', { type: 'image/png' }),
          meaning: 'A gentle touch',
        }],
      })).rejects.toThrow('connection reset');
    });
  });

  it('ignores a pre-create GET and confirms the created item with a newer GET', async () => {
    const createdItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc' as const,
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    let resolveStaleGet!: (response: Response) => void;
    const staleGet = new Promise<Response>(resolve => { resolveStaleGet = resolve; });
    let getCount = 0;
    const listResponse = (items: unknown[]) => new Response(JSON.stringify({ ok: true, items, limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'POST') {
        return new Response(JSON.stringify({ ok: true, item: createdItem }), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      getCount += 1;
      if (getCount === 1) return listResponse([]);
      if (getCount === 2) return staleGet;
      return listResponse([createdItem]);
    });
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    act(() => window.dispatchEvent(new Event('focus')));
    await waitFor(() => expect(getCount).toBe(2));
    let createPromise!: Promise<void>;
    act(() => {
      createPromise = result.current.create({
        toolId: createdItem.id,
        name: 'Feather',
        changeMode: 'press-swap',
        defaultImage: new File(['default'], 'default.png', { type: 'image/png' }),
        changeItems: [{
          image: new File(['pressed'], 'pressed.png', { type: 'image/png' }),
          meaning: 'A gentle touch',
        }],
      });
    });
    await waitFor(() => expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(true));
    resolveStaleGet(listResponse([]));
    await act(async () => { await createPromise; });

    expect(getCount).toBe(3);
    expect(result.current.registry.has(createdItem.id)).toBe(true);
  });

  it('removes a deleted item immediately and keeps deletion successful if the follow-up GET fails', async () => {
    const localItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [localItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, deletedId: localItem.id }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockRejectedValueOnce(new Error('refresh offline'));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(localItem.id)).toBe(true));

    await act(async () => {
      await expect(result.current.remove(localItem.id as `local-${string}`)).resolves.toBeUndefined();
    });

    expect(result.current.registry.has(localItem.id)).toBe(false);
    expect(result.current.refreshFailed).toBe(true);
  });

  it('ignores a pre-delete GET and confirms deletion with a newer GET', async () => {
    const localItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    let resolveStaleGet!: (response: Response) => void;
    const staleGet = new Promise<Response>(resolve => { resolveStaleGet = resolve; });
    let getCount = 0;
    const listResponse = (items: unknown[]) => new Response(JSON.stringify({ ok: true, items, limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'DELETE') {
        return new Response(JSON.stringify({ ok: true, deletedId: localItem.id }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      getCount += 1;
      if (getCount === 1) return listResponse([localItem]);
      if (getCount === 2) return staleGet;
      return listResponse([]);
    });
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(localItem.id)).toBe(true));

    act(() => window.dispatchEvent(new Event('focus')));
    await waitFor(() => expect(getCount).toBe(2));
    let removePromise!: Promise<void>;
    act(() => { removePromise = result.current.remove(localItem.id as `local-${string}`); });
    await waitFor(() => expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(true));
    resolveStaleGet(listResponse([localItem]));
    await act(async () => { await removePromise; });

    expect(getCount).toBe(3);
    expect(result.current.registry.has(localItem.id)).toBe(false);
  });

  it('refreshes the actual catalog after a failed delete', async () => {
    const localItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const listResponse = () => new Response(JSON.stringify({ ok: true, items: [localItem], limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(listResponse())
      .mockResolvedValueOnce(new Response(JSON.stringify({ error_code: 'tool_delete_failed' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(listResponse());
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(localItem.id)).toBe(true));

    await act(async () => {
      await expect(result.current.remove(localItem.id as `local-${string}`)).rejects.toThrow('tool_delete_failed');
    });

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(result.current.registry.has(localItem.id)).toBe(true);
  });

  it('confirms an uncertain delete only when the detail endpoint proves the tool is gone', async () => {
    const localItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [localItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ error_code: 'avatar_tool_delete_failed' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      // 列表缺席还不够：要一个明确的 tool_not_found 才算删掉了。
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: false, error_code: 'tool_not_found' }), {
        status: 404,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(localItem.id)).toBe(true));

    await act(async () => {
      await expect(result.current.remove(localItem.id as `local-${string}`)).resolves.toBeUndefined();
    });

    expect(result.current.registry.has(localItem.id)).toBe(false);
  });

  it('turns a delete revision conflict into the latest detail without removing the tool', async () => {
    const localItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-200',
      name: 'Feather 2',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=2',
      changeUrls: ['/change-000.png?v=2'],
    };
    const listResponse = () => new Response(JSON.stringify({ ok: true, items: [localItem], limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === 'DELETE') {
        return new Response(JSON.stringify({ ok: false, error_code: 'tool_revision_conflict' }), {
          status: 409,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith(localItem.id)) {
        return new Response(JSON.stringify({
          ok: true,
          limits: LIMITS,
          detail: {
            id: localItem.id,
            recordVersion: 2, revision: '2-200',
            name: 'Feather 2',
            changeMode: 'press-swap',
            defaultImage: { resource: 'default.png', url: '/default.png?v=2' },
            changeItems: [{ resource: 'change-000.png', url: '/change-000.png?v=2', meaning: 'Touch' }],
          },
        }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return listResponse();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(localItem.id)).toBe(true));

    let failure: unknown;
    await act(async () => {
      try {
        await result.current.remove(localItem.id as `local-${string}`, '2-100');
      } catch (error) {
        failure = error;
      }
    });

    expect(failure).toEqual(expect.objectContaining({
      name: 'LocalAvatarToolRevisionConflictError',
      currentDetail: expect.objectContaining({ revision: '2-200', name: 'Feather 2' }),
    }));
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/avatar-tools/${localItem.id}?base_revision=2-100`,
      expect.objectContaining({ method: 'DELETE' }),
    );
    expect(result.current.registry.has(localItem.id)).toBe(true);
  });

  it('rejects an uncertain delete when the tool is merely quarantined out of the list', async () => {
    const localItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=1',
      changeUrls: ['/change-000.png?v=1'],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [localItem], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ error_code: 'avatar_tool_delete_failed' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      }))
      // 被隔离的道具同样不在列表里，但它还在磁盘上 —— 不能当成删除成功。
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: false, error_code: 'record_invalid' }), {
        status: 404,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.registry.has(localItem.id)).toBe(true));

    await act(async () => {
      await expect(result.current.remove(localItem.id as `local-${string}`)).rejects.toThrow();
    });
  });

  it('refreshes while hidden when the desktop bridge requests local invalidation', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, items: [], limits: LIMITS }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });

    act(() => window.dispatchEvent(new Event('neko:refresh-local-avatar-tools')));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  });

  it('queues a fresh catalog fetch when desktop invalidation arrives during an older fetch', async () => {
    const oldItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-200',
      name: 'Old feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=old',
      changeUrls: ['/change-000.png?v=old'],
    };
    const newItem = {
      ...oldItem,
      revision: '2-300',
      name: 'New feather',
      defaultUrl: '/default.png?v=new',
      changeUrls: ['/change-000.png?v=new'],
    };
    let resolveOldFetch!: (response: Response) => void;
    const oldFetch = new Promise<Response>((resolve) => { resolveOldFetch = resolve; });
    const listResponse = (items: unknown[]) => new Response(JSON.stringify({ ok: true, items, limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn()
      .mockReturnValueOnce(oldFetch)
      .mockResolvedValueOnce(listResponse([newItem]));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

    act(() => window.dispatchEvent(new Event('neko:refresh-local-avatar-tools')));
    resolveOldFetch(listResponse([oldItem]));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(
      result.current.registry.getRegistration(newItem.id as `local-${string}`).definition.label,
    ).toEqual({ kind: 'literal', value: 'New feather' }));
  });

  it('queues a fresh catalog fetch when focus arrives during an older fetch', async () => {
    const oldItem = {
      id: 'local-12345678-1234-4123-8123-123456789abc',
      recordVersion: 2, revision: '2-200',
      name: 'Old feather',
      changeMode: 'press-swap',
      defaultUrl: '/default.png?v=old',
      changeUrls: ['/change-000.png?v=old'],
    };
    const newItem = {
      ...oldItem,
      revision: '2-300',
      name: 'New feather',
      defaultUrl: '/default.png?v=new',
      changeUrls: ['/change-000.png?v=new'],
    };
    let resolveOldFetch!: (response: Response) => void;
    const oldFetch = new Promise<Response>((resolve) => { resolveOldFetch = resolve; });
    const listResponse = (items: unknown[]) => new Response(JSON.stringify({ ok: true, items, limits: LIMITS }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    const fetchMock = vi.fn()
      .mockReturnValueOnce(oldFetch)
      .mockResolvedValueOnce(listResponse([newItem]));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

    act(() => window.dispatchEvent(new Event('focus')));
    resolveOldFetch(listResponse([oldItem]));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(
      result.current.registry.getRegistration(newItem.id as `local-${string}`).definition.label,
    ).toEqual({ kind: 'literal', value: 'New feather' }));
  });

  it('publishes a valid v3 tool to both management and the phase-5 runtime registry', async () => {
    const v2Id = 'local-12345678-1234-4123-8123-123456789abc' as const;
    const v3Id = 'local-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' as const;
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ok: true,
      limits: LIMITS,
      items: [
        {
          recordVersion: 2,
          id: v2Id,
          revision: '2-100',
          name: 'Runnable',
          changeMode: 'press-swap',
          defaultUrl: '/v2.png?v=1',
          changeUrls: ['/v2-change.png?v=1'],
        },
        {
          recordVersion: 3,
          id: v3Id,
          revision: '3-100',
          name: 'Editable flow',
          initialImageUrl: '/v3.png?v=1',
          runtime: {
            images: [{ id: 'img-initial', url: '/v3.png?v=1', hasMeaning: false }],
            initialImageId: 'img-initial',
            initialInteractionIds: ['ix-click'],
            interactions: [{
              id: 'ix-click',
              trigger: { kind: 'mouse-click' },
              actions: { press: { kind: 'keep' }, release: { kind: 'keep' } },
            }],
            links: [{ from: 'ix-click', to: 'ix-click' }],
          },
        },
      ],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));

    const { result } = renderHook(() => useLocalAvatarToolCatalog());
    await waitFor(() => expect(result.current.authoritativeLoaded).toBe(true));

    expect(result.current.registry.has(v2Id)).toBe(true);
    expect(result.current.registry.has(v3Id)).toBe(true);
    expect(result.current.items.map(item => item.id)).toEqual([
      'lollipop', 'fist', 'hammer', 'rps', v2Id, v3Id,
    ]);
    expect(result.current.items.find(item => item.id === v3Id)?.iconImagePath).toBe('/v3.png?v=1');
  });
});

const LIMITS = {
  maxTools: 64,
  maxNameChars: 20,
  maxMeaningChars: 100,
  maxChangeImages: 16,
  maxImages: 17,
  maxInteractions: 16,
  maxLinks: 32,
  maxDelayMs: 600000,
  maxImageBytes: 8_388_608,
  maxImagePixels: 16_000_000,
  maxAudioBytes: 5_242_880,
  maxAudioDurationMs: 10_000,
  maxTotalBytes: 268_435_456,
};
