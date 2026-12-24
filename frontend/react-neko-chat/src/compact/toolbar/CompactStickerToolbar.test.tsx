import { useLayoutEffect, type FormEvent as ReactFormEvent } from 'react';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CompactStickerPopoverContent } from './CompactStickerPopover';
import { resetCachedToolbarCsrfTokenForTest } from './compactToolbarMutation';
import {
  DEFAULT_STICKER_LIMITS,
  STICKER_BURST_MERGE_MS,
  clampStickerDescription,
  clampStickerLabel,
  deleteUserSticker,
  fetchStickerCatalog,
  formatStickerErrorMessage,
  normalizeStickerField,
  updateUserSticker,
  updateUserStickerPreferences,
  uploadUserSticker,
  type UserStickerItem,
} from './compactToolbarStickers';
import {
  useCompactToolbarStickers,
  type StickerBatchFlushPayload,
  type StickerOptimisticUpdatePayload,
} from './useCompactToolbarStickers';
import MessageBlockView from '../../messages/MessageBlockView';
import MessageBubble from '../../full/MessageBubble';
import { extractBlockPreviewParts, hasRichCompanionPreviewBlock } from '../../messages/messagePreview';
import { isStickerOnlyMessage, parseChatMessage, type ChatMessage } from '../../message-schema';

const SAMPLE_ITEMS: UserStickerItem[] = [
  {
    id: 'builtin-cat-happy',
    kind: 'builtin',
    label: '开心转圈',
    labelKey: 'chat.stickerBuiltinCatHappy',
    description: '一只开心转圈的白猫',
    url: '/api/stickers/builtin-cat-happy/file',
    mime: 'image/png',
    width: 128,
    height: 128,
    animated: false,
    hidden: false,
    createdAt: 0,
    updatedAt: 0,
  },
  {
    id: 'sticker-11111111-1111-4111-8111-111111111111',
    kind: 'custom',
    label: '摸鱼猫',
    description: '戴墨镜摸鱼喝奶茶的小猫',
    url: '/api/stickers/sticker-11111111-1111-4111-8111-111111111111/file',
    mime: 'image/png',
    width: 256,
    height: 256,
    animated: false,
    hidden: false,
    visionStatus: 'ok',
    createdAt: 1000,
    updatedAt: 1000,
  },
];

function HookHarness({
  assistantSpeaking,
  visitActive = false,
  visitRecipient = '',
  voiceActive = false,
  characterKey = 'Yui',
  onOptimisticUpdate,
  onOptimisticDiscard,
  onFlushBatch,
}: {
  assistantSpeaking: boolean;
  visitActive?: boolean;
  visitRecipient?: string;
  voiceActive?: boolean;
  characterKey?: string;
  onOptimisticUpdate: (payload: StickerOptimisticUpdatePayload) => void;
  onOptimisticDiscard: (messageId: string) => void;
  onFlushBatch: (payload: StickerBatchFlushPayload) => void;
}) {
  const hook = useCompactToolbarStickers({
    enabled: true,
    popoverOpen: false,
    assistantSpeaking,
    visitActive,
    visitRecipient,
    voiceActive,
    characterKey,
    onOptimisticUpdate,
    onOptimisticDiscard,
    onFlushBatch,
  });
  return (
    <div>
      <span data-testid="pending-count">{hook.pendingCount}</span>
      <span data-testid="waiting-speech">{hook.pendingWaitingSpeech ? 'yes' : 'no'}</span>
      <button type="button" onClick={() => hook.queueStickerSend(SAMPLE_ITEMS[0])}>send-0</button>
      <button type="button" onClick={() => hook.queueStickerSend(SAMPLE_ITEMS[1])}>send-1</button>
      <button type="button" onClick={() => hook.flushPending({ force: true })}>flush-force</button>
    </div>
  );
}

describe('sticker schema, blocks, and previews', () => {
  it('parses sticker blocks, detects sticker-only messages, and formats previews', () => {
    const parsed = parseChatMessage({
      id: 'm-sticker-1',
      role: 'user',
      author: 'Me',
      time: '12:00',
      blocks: [
        {
          type: 'sticker',
          stickerId: 'builtin-cat-happy',
          url: '/api/stickers/builtin-cat-happy/file',
          label: '开心转圈',
          description: '一只开心转圈的白猫',
        },
      ],
      status: 'sent',
    });

    expect(isStickerOnlyMessage(parsed)).toBe(true);
    expect(hasRichCompanionPreviewBlock(parsed)).toBe(true);
    expect(extractBlockPreviewParts(parsed.blocks)).toEqual(['[Sticker: 开心转圈]']);

    const { container } = render(<MessageBubble message={parsed} />);
    expect(container.querySelector('.message-bubble-sticker-only')).not.toBeNull();
    expect(container.querySelector('.message-block-sticker img')?.getAttribute('src')).toBe(
      '/api/stickers/builtin-cat-happy/file',
    );
    expect(container.querySelector('.message-sticker-caption')?.textContent).toBe('开心转圈');
  });

  it('falls back to a compact tag when sticker image fails to load', () => {
    const msg: ChatMessage = {
      id: 'm-sticker-err',
      role: 'user',
      author: 'Me',
      time: '12:01',
      blocks: [
        {
          type: 'sticker',
          stickerId: 'sticker-missing',
          url: '/api/stickers/sticker-missing/file',
          label: '摸鱼猫',
        },
      ],
    };
    const { container } = render(<MessageBlockView block={msg.blocks[0]} message={msg} />);
    const img = container.querySelector('img');
    expect(img).not.toBeNull();
    fireEvent.error(img!);
    expect(container.querySelector('.message-block-sticker--fallback')?.textContent).toBe('[摸鱼猫]');
  });

  it('clamps sticker short labels to <7 chars (max 6)', () => {
    expect(clampStickerLabel('  开心转圈圈呀呀  ')).toBe('开心转圈圈呀');
    expect(Array.from(clampStickerLabel('123456789')).length).toBe(6);
  });

  it('collapses whitespace for both fields and removes surrounding quotes only from labels', () => {
    const raw = '  【“a\u0001 \u3000b”】  ';
    expect(normalizeStickerField('label', raw)).toBe('a b');
    expect(normalizeStickerField('description', raw)).toBe('【“a b”】');
    expect(normalizeStickerField('label', '😀\ud800123456')).toBe('😀12345');
    expect(normalizeStickerField('description', '😀'.repeat(201))).toBe('😀'.repeat(200));
  });
});

describe('sticker requests', () => {
  afterEach(() => {
    resetCachedToolbarCsrfTokenForTest();
    vi.unstubAllGlobals();
    delete window.nekoLocalMutationSecurity;
  });

  it('refreshes a rejected upload once and preserves the multipart file and fields', async () => {
    const refreshToken = vi.fn();
    window.nekoLocalMutationSecurity = {
      getMutationHeaders: vi.fn()
        .mockResolvedValueOnce({ 'X-CSRF-Token': 'old' })
        .mockResolvedValueOnce({ 'X-CSRF-Token': 'new' }),
      refreshToken,
    };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ error_code: 'csrf_validation_failed' }, { status: 403 }))
      .mockResolvedValueOnce(Response.json({ ok: true, item: SAMPLE_ITEMS[1] }, { status: 201 }));
    vi.stubGlobal('fetch', fetchMock);

    const file = new File(['png'], 'cat.png', { type: 'image/png' });
    const result = await uploadUserSticker(file, { language: 'zh-CN' });
    expect(result.item.id).toBe(SAMPLE_ITEMS[1].id);
    expect(refreshToken).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    fetchMock.mock.calls.forEach(([url, init], index) => {
      expect(url).toBe('/api/stickers');
      expect(init).toMatchObject({ method: 'POST', credentials: 'same-origin' });
      expect(init?.headers).toEqual({ 'X-CSRF-Token': index ? 'new' : 'old' });
      const form = init?.body as FormData;
      expect(form.get('file')).toMatchObject({ name: 'cat.png', type: 'image/png', size: file.size });
      expect(form.get('auto_describe')).toBe('true');
      expect(form.get('language')).toBe('zh-CN');
    });
  });

  it.each([
    ['disconnect', () => Promise.reject(new TypeError('offline'))],
    ['bad JSON', () => new Response('{', { status: 201 })],
    ['missing ID', () => Response.json({ ok: true, item: {} }, { status: 201 })],
    ['timeout', () => new Response(null, { status: 408 })],
    ['gateway failure', () => new Response(null, { status: 502 })],
  ] as const)('refreshes the catalog without replaying an unconfirmed upload after %s', async (_, response) => {
    window.nekoLocalMutationSecurity = { getMutationHeaders: vi.fn().mockResolvedValue({ 'X-CSRF-Token': 'token' }) };
    const fetchMock = vi.fn(async () => response());
    vi.stubGlobal('fetch', fetchMock);
    const refresh = vi.fn();
    window.addEventListener('neko:stickers-updated', refresh);
    try {
      await expect(uploadUserSticker(new Blob(['png']))).rejects.toMatchObject({
        code: 'upload_unconfirmed', message: expect.stringMatching(/check your stickers/i),
      });
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(refresh).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener('neko:stickers-updated', refresh);
    }
  });

  it('bounds the upload through the response body and never replays it on timeout', async () => {
    window.nekoLocalMutationSecurity = { getMutationHeaders: () => ({ 'X-CSRF-Token': 'token' }) };
    const controller = new AbortController();
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(controller.signal);
    const fetchMock = vi.fn<typeof fetch>(async (_url, init) => {
      const response = new Response(null, { status: 201 });
      response.json = () => new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(controller.signal.reason));
        controller.abort();
        if (!init?.signal) reject(new Error('missing signal'));
      });
      return response;
    });
    vi.stubGlobal('fetch', fetchMock);
    try {
      await expect(uploadUserSticker(new Blob(['png']))).rejects.toMatchObject({ code: 'upload_unconfirmed' });
      expect(timeout).toHaveBeenCalledWith(45_000);
      expect(fetchMock.mock.calls[0][1]?.signal).toBe(controller.signal);
      expect(fetchMock).toHaveBeenCalledTimes(1);
    } finally {
      timeout.mockRestore();
    }
  });

  it.each([[503, 'manifest_corrupted'], [413, 'image_too_large']] as const)(
    'preserves explicit upload rejection %s %s', async (status, code) => {
      window.nekoLocalMutationSecurity = { getMutationHeaders: vi.fn().mockResolvedValue({ 'X-CSRF-Token': 'token' }) };
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ ok: false, error_code: code }, { status })));
      await expect(uploadUserSticker(new Blob(['png']))).rejects.toMatchObject({ code, status });
    },
  );

  it('uses page_config without the host helper, preserving JSON headers and leaving GET alone', async () => {
    const item = SAMPLE_ITEMS[1];
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ ok: true, items: [item] }))
      .mockResolvedValueOnce(Response.json({ autostart_csrf_token: 'page-token' }))
      .mockResolvedValueOnce(Response.json({ ok: true, item }))
      .mockResolvedValueOnce(Response.json({ ok: true, items: [item] }))
      .mockResolvedValueOnce(Response.json({ ok: true, deletedId: item.id }));
    vi.stubGlobal('fetch', fetchMock);

    await fetchStickerCatalog('en');
    await updateUserSticker(item.id, { label: 'cat' });
    await updateUserStickerPreferences({ order: [item.id] });
    await deleteUserSticker(item.id);
    const headers = { 'X-CSRF-Token': 'page-token' };
    const jsonHeaders = { ...headers, 'Content-Type': 'application/json' };
    expect(fetchMock.mock.calls).toMatchObject([
      ['/api/stickers?language=en', { method: 'GET' }],
      ['/api/config/page_config', { cache: 'no-store' }],
      [`/api/stickers/${item.id}`, { method: 'PATCH', headers: jsonHeaders }],
      ['/api/stickers/order', { method: 'PUT', headers: jsonHeaders }],
      [`/api/stickers/${item.id}`, { method: 'DELETE', headers }],
    ]);
    expect(fetchMock.mock.calls[0][1]?.headers).toBeUndefined();
  });

  it.each([
    ['edit', () => updateUserSticker('sticker-1', { label: 'cat', description: 'old meaning' })],
    ['order', () => updateUserStickerPreferences({ order: ['cat', 'fish'] })],
    ['visibility', () => updateUserStickerPreferences({ hiddenBuiltins: ['cat'] })],
  ] as const)(
    'refreshes the token without replaying a rejected %s snapshot',
    async (_name, submit) => {
      const refreshToken = vi.fn();
      window.nekoLocalMutationSecurity = {
        getMutationHeaders: () => ({ 'X-CSRF-Token': 'old' }),
        refreshToken,
      };
      const fetchMock = vi.fn(async () => Response.json({ error_code: 'csrf_validation_failed' }, { status: 403 }));
      vi.stubGlobal('fetch', fetchMock);
      await expect(submit()).rejects.toMatchObject({
        code: 'csrf_validation_failed', status: 403,
      });
      expect(refreshToken).toHaveBeenCalledTimes(1);
      expect(fetchMock).toHaveBeenCalledTimes(1);
    },
  );

  it.each([
    ['csrf_validation_failed', 2],
    ['local_access_required', 1],
  ] as const)('bounds retries for 403 %s', async (code, attempts) => {
    const refreshToken = vi.fn();
    window.nekoLocalMutationSecurity = {
      getMutationHeaders: () => ({ 'X-CSRF-Token': 'token' }),
      refreshToken,
    };
    const fetchMock = vi.fn(async () => Response.json({ error_code: code }, { status: 403 }));
    vi.stubGlobal('fetch', fetchMock);
    await expect(deleteUserSticker('sticker-1')).rejects.toMatchObject({ code, status: 403 });
    expect(fetchMock).toHaveBeenCalledTimes(attempts);
    expect(refreshToken).toHaveBeenCalledTimes(attempts - 1);
  });
});

describe('sticker catalog recovery', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    delete window.nekoLocalMutationSecurity;
    resetCachedToolbarCsrfTokenForTest();
  });

  async function setupRecovery(scenario: 'csrf' | 'degraded' | 'loaded' = 'csrf') {
    window.nekoLocalMutationSecurity = {
      getMutationHeaders: () => ({ 'X-CSRF-Token': 'token' }),
      refreshToken: vi.fn(),
    };
    const catalog = { ok: true, items: SAMPLE_ITEMS };
    const initial = scenario === 'degraded' ? { ok: true, items: [SAMPLE_ITEMS[0]], degraded: true } : catalog;
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json(initial));
    const onFlushBatch = vi.fn<(payload: StickerBatchFlushPayload) => void>();
    if (scenario === 'csrf') {
      fetchMock.mockResolvedValueOnce(Response.json({ error_code: 'csrf_validation_failed' }, { status: 403 }));
    }
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useCompactToolbarStickers({
      enabled: true, popoverOpen: false, assistantSpeaking: false, visitActive: false,
      voiceActive: false, characterKey: 'Yui', onFlushBatch,
    }));
    await act(async () => { await result.current.refresh(); });
    return { result, fetchMock, catalog, onFlushBatch };
  }

  const pendingCatalog: typeof fetch = (_url, init) => new Promise<Response>((_resolve, reject) => {
    init!.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
  });

  it('waits for a replacement catalog when another window supersedes the recovery GET', async () => {
    const { result, fetchMock, catalog } = await setupRecovery();
    let finish!: (response: Response) => void;
    fetchMock.mockImplementationOnce(pendingCatalog)
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    let rejected!: Promise<unknown>;
    act(() => {
      rejected = result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id).catch(error => error);
    });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    await act(async () => { window.dispatchEvent(new Event('neko:stickers-updated')); });
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(result.current.mutating).toBe(true);
    await act(async () => {
      finish(Response.json({ ...catalog, hiddenBuiltins: ['other'] }));
      expect(await rejected).toMatchObject({ code: 'csrf_validation_failed', status: 403 });
    });
    expect(result.current.mutating).toBe(false);
    expect(result.current.hiddenBuiltins).toEqual(['other']);
  });

  it('displays built-ins on a degraded first load without submitting the default preferences', async () => {
    const { result, fetchMock, catalog } = await setupRecovery('degraded');
    expect(result.current.items.map(item => item.id)).toEqual([SAMPLE_ITEMS[0].id]);
    fetchMock.mockResolvedValueOnce(Response.json({ ...catalog, hiddenBuiltins: ['other'] }));
    await act(async () => {
      await expect(result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id)).rejects.toMatchObject({ code: 'manifest_corrupted' });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'GET']);
    expect(result.current.hiddenBuiltins).toEqual(['other']);
  });

  it('keeps drafts and earlier clicks but stops new sends of missing custom stickers during degraded reads', async () => {
    const { result, fetchMock, catalog, onFlushBatch } = await setupRecovery('loaded');
    const [builtin, custom] = result.current.items;
    const send = result.current.queueStickerSend;
    const changed = { ...custom, description: 'current meaning' };
    fetchMock.mockResolvedValueOnce(Response.json({ ok: true, items: [builtin], degraded: true }))
      .mockResolvedValueOnce(Response.json({ ok: true, items: [builtin, changed], degraded: true }))
      .mockResolvedValueOnce(Response.json(catalog));
    act(() => { expect(send(custom)).toBe(true); });
    await act(async () => { await result.current.refresh(); });
    expect(result.current.items).toEqual([builtin, custom]);
    expect(result.current.visibleItems).toEqual([builtin]);
    act(() => {
      expect(send(custom)).toBe(false);
      expect(result.current.queueStickerSend(builtin)).toBe(true);
      result.current.flushPending({ force: true });
    });
    expect(onFlushBatch.mock.calls[0][0].items.map(item => item.id)).toEqual([custom.id, builtin.id]);
    await act(async () => { await result.current.refresh(); });
    expect(result.current.visibleItems[1].description).toBe(changed.description);
    act(() => {
      expect(send(custom)).toBe(true);
      result.current.flushPending({ force: true });
    });
    expect(onFlushBatch.mock.calls[1][0].items[0].description).toBe(changed.description);
    await act(async () => { await result.current.refresh(); });
    expect(result.current.visibleItems).toEqual([builtin, custom]);
    act(() => {
      expect(send(custom)).toBe(true);
      result.current.flushPending({ force: true });
    });
    expect(onFlushBatch.mock.calls[2][0].items[0].description).toBe(custom.description);
  });

  it('uses readable preferences for sending across partial reads without replacing management records', async () => {
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const [builtin, custom] = SAMPLE_ITEMS;
    const partial = { ...catalog, degraded: true, hiddenBuiltinsAvailable: true, hiddenBuiltins: [builtin.id] };
    fetchMock.mockResolvedValueOnce(Response.json(partial))
      .mockResolvedValueOnce(Response.json({ ...partial, hiddenBuiltinsAvailable: false, hiddenBuiltins: [] }))
      .mockResolvedValueOnce(Response.json({ ...partial, hiddenBuiltins: [], orderAvailable: true, order: [custom.id, builtin.id] }))
      .mockResolvedValueOnce(Response.json(catalog));
    for (let i = 0; i < 2; i++) {
      await act(async () => { await result.current.refresh(); });
      expect(result.current.visibleItems).toEqual([custom]);
      expect(result.current.queueStickerSend(builtin)).toBe(false);
      expect(result.current.items).toEqual(SAMPLE_ITEMS);
    }
    await act(async () => { await result.current.refresh(); });
    expect(result.current.visibleItems).toEqual([custom, builtin]);
    expect(result.current.items).toEqual(SAMPLE_ITEMS);
    await act(async () => {
      await expect(result.current.toggleBuiltinHidden(builtin.id)).rejects.toMatchObject({ code: 'manifest_corrupted' });
    });
    expect(fetchMock.mock.calls.every(([, init]) => init?.method === 'GET')).toBe(true);
    expect(result.current.visibleItems).toEqual(SAMPLE_ITEMS);
  });

  it('offers newly readable custom stickers without replacing the complete management list', async () => {
    const { result, fetchMock, onFlushBatch } = await setupRecovery('loaded');
    const [builtin, old] = result.current.items;
    const added = { ...old, id: 'new', description: 'newly readable' };
    fetchMock.mockResolvedValueOnce(Response.json({ ok: true, degraded: true, items: [builtin, added] }));
    await act(async () => { await result.current.refresh(); });
    expect(result.current.items).toEqual([builtin, old]);
    expect(result.current.visibleItems).toEqual([builtin, added]);
    act(() => {
      expect(result.current.queueStickerSend(old)).toBe(false);
      expect(result.current.queueStickerSend(added)).toBe(true);
      result.current.flushPending({ force: true });
    });
    expect(onFlushBatch.mock.calls[0][0].items[0]).toMatchObject({ id: added.id, description: added.description });
  });

  it.each([
    [1000, 'confirmed'],
    [3000, 'newer catalog'],
  ] as const)('reconciles PATCH with a partial catalog dated %s while retaining queued text', async (time, expected) => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock, onFlushBatch } = await setupRecovery('loaded');
    const [builtin, custom] = result.current.items;
    const send = result.current.queueStickerSend;
    const confirmed = { ...custom, description: 'confirmed', updatedAt: 2000 };
    const partial = { ...custom, description: time === 1000 ? custom.description : 'newer catalog', updatedAt: time };
    let finishRead!: (response: Response) => void;
    let finishPatch!: (response: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finishRead = resolve; }))
      .mockImplementationOnce(() => new Promise(resolve => { finishPatch = resolve; }))
      .mockRejectedValueOnce(new TypeError('offline'));
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    let write!: Promise<unknown>;
    await act(async () => {
      expect(send(custom)).toBe(true);
      void result.current.refresh({ silent: true });
      write = result.current.editSticker(custom.id, { description: confirmed.description });
    });
    await act(async () => {
      finishRead(Response.json({ ok: true, items: [builtin, partial], degraded: true }));
    });
    await act(async () => {
      finishPatch(Response.json({ ok: true, item: confirmed }));
      await write;
    });
    expect(result.current.loadError).toBeTruthy();
    expect(result.current.visibleItems[1].description).toBe(expected);
    act(() => {
      expect(send(custom)).toBe(true);
      result.current.flushPending({ force: true });
    });
    expect(onFlushBatch.mock.calls[0][0].items.map(entry => entry.description)).toEqual([custom.description, expected]);
  });

  it.each(['PATCH', 'DELETE'])('keeps unavailable stickers out of the grid after a confirmed %s', async method => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock } = await setupRecovery('loaded');
    const [builtin, custom] = result.current.items;
    const partial = method === 'PATCH' ? [builtin] : [builtin, custom];
    let finish!: (response: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(Response.json({ ok: true, degraded: true, items: partial }))
      .mockRejectedValueOnce(new TypeError('offline'));
    let write!: Promise<unknown>;
    await act(async () => {
      write = method === 'PATCH' ? result.current.editSticker(custom.id, { description: 'confirmed' })
        : result.current.removeSticker(custom.id);
    });
    await act(async () => { await result.current.refresh({ silent: true }); });
    await act(async () => {
      finish(Response.json(method === 'PATCH'
        ? { ok: true, item: { ...custom, description: 'confirmed', updatedAt: 2000 } }
        : { ok: true, deletedId: custom.id }));
      await write;
    });
    expect(result.current.visibleItems).toEqual([builtin]);
    expect(result.current.queueStickerSend(custom)).toBe(false);
  });

  it('updates partial listings until a complete catalog has been applied', async () => {
    const { result, fetchMock, catalog } = await setupRecovery('degraded');
    const partial = { ...catalog, degraded: true };
    fetchMock.mockResolvedValueOnce(Response.json(partial))
      .mockResolvedValueOnce(Response.json({ ...catalog, hiddenBuiltins: ['other'] }))
      .mockResolvedValueOnce(Response.json(partial));
    await act(async () => { await result.current.refresh(); });
    expect(result.current.items).toHaveLength(2);
    await act(async () => {
      await expect(result.current.moveSticker(SAMPLE_ITEMS[0].id, 1)).rejects.toMatchObject({ code: 'manifest_corrupted' });
    });
    await act(async () => { await result.current.refresh(); });
    expect(result.current.hiddenBuiltins).toEqual(['other']);
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'GET', 'GET', 'GET']);
  });

  it.each(['pending', 'failed'])('blocks stale preferences during a %s cross-window refresh', async phase => {
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    if (phase === 'pending') {
      fetchMock.mockImplementationOnce(pendingCatalog);
    } else {
      fetchMock.mockRejectedValueOnce(new TypeError('offline'));
    }
    const current = { ...catalog, hiddenBuiltins: ['other'] };
    fetchMock.mockImplementation(async () => Response.json(current));
    await act(async () => { window.dispatchEvent(new Event('neko:stickers-updated')); });
    await act(async () => {
      await expect(result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id)).rejects.toMatchObject({ code: 'catalog_stale' });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'GET', 'GET']);
    await act(async () => { await result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id); });
    expect(JSON.parse(fetchMock.mock.calls[3][1]!.body as string).hiddenBuiltins).toEqual(['other', SAMPLE_ITEMS[0].id]);
  });

  it.each([
    ['visibility', 'failed'],
    ['order', 'complete'],
    ['edit', 'complete'],
    ['edit', 'silent'],
    ['visibility', 'silent'],
  ])('cancels a queued %s write when a refresh finishes before the token (%s)', async (action, phase) => {
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    let release!: () => void;
    const headers = new Promise<Record<string, string>>(resolve => {
      release = () => resolve({ 'X-CSRF-Token': 'current' });
    });
    window.nekoLocalMutationSecurity = { getMutationHeaders: () => headers, refreshToken: vi.fn() };
    const current = { ...catalog, items: [SAMPLE_ITEMS[0], { ...SAMPLE_ITEMS[1], label: 'new' }], hiddenBuiltins: ['other'] };
    if (phase === 'failed') fetchMock.mockRejectedValueOnce(new TypeError('offline'));
    fetchMock.mockImplementation(async () => Response.json(current));
    let queued!: Promise<unknown>;
    await act(async () => {
      // On reopen, the GET can already be in flight when the user clicks Save.
      const refresh = phase === 'silent' ? result.current.refresh({ silent: true }) : undefined;
      const request = action === 'edit' ? result.current.editSticker(SAMPLE_ITEMS[1].id, { label: 'cat' })
        : action === 'order' ? result.current.moveSticker(SAMPLE_ITEMS[0].id, 1)
          : result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id);
      queued = request.catch(error => error);
      if (refresh) await refresh;
      else window.dispatchEvent(new Event('neko:stickers-updated'));
    });
    if (phase !== 'failed') expect(result.current.items[1].label).toBe('new');
    await act(async () => {
      release();
      expect(await queued).toMatchObject({ code: 'catalog_stale' });
    });
    expect(fetchMock.mock.calls.every(([, init]) => init?.method === 'GET')).toBe(true);
    expect(result.current.mutating).toBe(false);
    expect(result.current.hiddenBuiltins).toEqual(['other']);
  });

  it.each(['disconnect', 'invalid response', 'gateway error'])(
    'reconciles an unconfirmed preference write without replaying it (%s)',
    async failure => {
      vi.stubGlobal('BroadcastChannel', undefined);
      const { result, fetchMock, catalog } = await setupRecovery('loaded');
      const first = SAMPLE_ITEMS[0].id;
      const saved = { ...catalog, hiddenBuiltins: [first] };
      const next = { ...saved, hiddenBuiltins: [first, 'other'] };
      fetchMock.mockImplementationOnce(async () => {
        if (failure === 'disconnect') throw new TypeError('offline');
        return failure === 'gateway error' ? new Response(null, { status: 502 }) : Response.json({ ok: true });
      }).mockResolvedValueOnce(Response.json(saved))
        .mockResolvedValueOnce(Response.json(next))
        .mockResolvedValueOnce(Response.json(next));
      await act(async () => { await expect(result.current.toggleBuiltinHidden(first)).rejects.toThrow(); });
      expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PUT', 'GET']);
      expect(result.current.hiddenBuiltins).toEqual([first]);
      await act(async () => { await result.current.toggleBuiltinHidden('other'); });
      expect(JSON.parse(fetchMock.mock.calls[3][1]!.body as string).hiddenBuiltins).toEqual([first, 'other']);
      expect(result.current.hiddenBuiltins).toEqual(next.hiddenBuiltins);
      expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PUT', 'GET', 'PUT', 'GET']);
    },
  );

  it('blocks the next write if the read after a lost edit response also fails', async () => {
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const item = { ...SAMPLE_ITEMS[1], label: 'saved' };
    fetchMock.mockRejectedValueOnce(new TypeError('lost response'))
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValueOnce(Response.json({ ...catalog, items: [item] }));
    await act(async () => {
      await expect(result.current.editSticker(item.id, { label: item.label })).rejects.toThrow('lost response');
    });
    await act(async () => {
      await expect(result.current.moveSticker(SAMPLE_ITEMS[0].id, 1)).rejects.toMatchObject({ code: 'catalog_stale' });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PATCH', 'GET', 'GET']);
    expect(result.current.items[0].label).toBe('saved');
  });

  it('cancels a CSRF delete retry if the sticker changed during token refresh', async () => {
    const { result, fetchMock, catalog } = await setupRecovery('csrf');
    const item = { ...SAMPLE_ITEMS[1], label: 'new' };
    fetchMock.mockResolvedValueOnce(Response.json({ ...catalog, items: [item] }));
    window.nekoLocalMutationSecurity = {
      getMutationHeaders: () => ({ 'X-CSRF-Token': 'token' }),
      refreshToken: () => result.current.refresh({ silent: true }),
    };
    await act(async () => {
      await expect(result.current.removeSticker(item.id)).rejects.toMatchObject({ code: 'catalog_stale' });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'DELETE', 'GET']);
    expect(result.current.items[0].label).toBe('new');
  });

  it.each([true, false])('rechecks an unconfirmed deletion before allowing edits (read succeeds: %s)', async succeeds => {
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const item = SAMPLE_ITEMS[1];
    const deleted = { ...catalog, items: [SAMPLE_ITEMS[0]] };
    fetchMock.mockRejectedValueOnce(new TypeError('lost delete response'));
    if (!succeeds) fetchMock.mockRejectedValueOnce(new TypeError('offline'));
    fetchMock.mockResolvedValueOnce(Response.json(deleted));
    await act(async () => {
      await expect(result.current.removeSticker(item.id)).rejects.toThrow('lost delete response');
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'DELETE', 'GET']);
    if (!succeeds) {
      await act(async () => {
        await expect(result.current.editSticker(item.id, { label: 'cat' })).rejects.toMatchObject({ code: 'catalog_stale' });
      });
      expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'DELETE', 'GET', 'GET']);
    }
    expect(result.current.items.some(entry => entry.id === item.id)).toBe(false);
    expect(result.current.mutating).toBe(false);
  });

  it('does not refresh after a definite validation rejection', async () => {
    const { result, fetchMock } = await setupRecovery('loaded');
    fetchMock.mockResolvedValueOnce(Response.json({ error_code: 'label_empty' }, { status: 400 }));
    await act(async () => {
      await expect(result.current.editSticker(SAMPLE_ITEMS[1].id, { label: '' })).rejects.toMatchObject({ code: 'label_empty' });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PATCH']);
  });

  it.each([
    [null, 2000, 'mine'],
    [1500, 2000, 'mine'],
    [2000, 2000, 'other'],
    [3000, 2000, 'other'],
    [Number.MAX_SAFE_INTEGER, 2000, 'mine'],
    [Number.MAX_SAFE_INTEGER + 1, 2000, 'mine'],
    [Number.MAX_SAFE_INTEGER, Number.MAX_SAFE_INTEGER - 1, 'other'],
    [Number.MAX_SAFE_INTEGER - 1, Number.MAX_SAFE_INTEGER, 'mine'],
    [2000, Number.MAX_SAFE_INTEGER, 'other'],
    [2000, Number.MAX_SAFE_INTEGER - 1, 'other'],
  ] as const)('preserves the freshest text when GET %s races PATCH %s and the next GET fails', async (time, patchTime, expected) => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const item = { ...SAMPLE_ITEMS[1], label: 'mine', updatedAt: patchTime };
    let finish!: (response: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    let write!: Promise<unknown>;
    await act(async () => { write = result.current.editSticker(item.id, { label: item.label }); });
    if (time !== null) {
      const other = { ...item, label: 'other', updatedAt: time };
      fetchMock.mockResolvedValueOnce(Response.json({ ...catalog, items: [SAMPLE_ITEMS[0], other] }));
      await act(async () => { window.dispatchEvent(new Event('neko:stickers-updated')); });
      expect(result.current.items[1].label).toBe('other');
    }
    fetchMock.mockRejectedValueOnce(new TypeError('offline'));
    await act(async () => {
      finish(Response.json({ ok: true, item }));
      await write;
    });
    expect(result.current.items[1].label).toBe(expected);
    expect(result.current.loadError).toBeTruthy();
  });

  it.each([
    ['order', 'before'],
    ['order', 'during'],
    ['visibility', 'before'],
    ['visibility', 'during'],
  ])('shows confirmed %s if a GET started %s PUT reads the original preferences', async (field, phase) => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const [builtin, custom] = SAMPLE_ITEMS;
    const changed = { ...custom, label: 'edited' };
    let finishRead!: (response: Response) => void;
    let finishPut!: (response: Response) => void;
    const read = () => new Promise<Response>(resolve => { finishRead = resolve; });
    const put = () => new Promise<Response>(resolve => { finishPut = resolve; });
    fetchMock.mockImplementationOnce(phase === 'before' ? read : put)
      .mockImplementationOnce(phase === 'before' ? put : read)
      .mockRejectedValueOnce(new TypeError('offline'));
    let write!: Promise<void>;
    await act(async () => {
      if (phase === 'before') void result.current.refresh({ silent: true });
      write = field === 'order' ? result.current.moveSticker(builtin.id, 1)
        : result.current.toggleBuiltinHidden(builtin.id);
    });
    if (phase === 'during') await act(async () => { void result.current.refresh({ silent: true }); });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method))
      .toEqual(phase === 'before' ? ['GET', 'GET', 'PUT'] : ['GET', 'PUT', 'GET']);
    await act(async () => { finishRead(Response.json({ ...catalog, items: [builtin, changed] })); });
    await act(async () => {
      const preference = field === 'order' ? { order: [custom.id, builtin.id] } : { hiddenBuiltins: [builtin.id] };
      finishPut(Response.json({ ...catalog, ...preference }));
      await write;
    });
    expect(result.current.loadError).toBeTruthy();
    expect(result.current.visibleItems[0]).toMatchObject({ id: custom.id, label: changed.label });
    expect(result.current.hiddenBuiltins).toEqual(field === 'order' ? [] : [builtin.id]);
    if (field === 'visibility') expect(result.current.queueStickerSend(builtin)).toBe(false);
    expect(result.current.mutating).toBe(false);
  });

  it.each([
    ['order', 'changed'],
    ['order', 'restored'],
    ['visibility', 'changed'],
    ['visibility', 'restored'],
  ])('preserves the latest %s when it was %s before a delayed PUT and its refresh fails', async (field, phase) => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock } = await setupRecovery('loaded');
    const [first, custom] = SAMPLE_ITEMS;
    const second = { ...first, id: 'builtin-cat-calm' };
    const catalog = { ok: true, items: [first, second, custom] };
    const latest = field === 'order'
      ? { order: [custom.id, second.id, first.id] } : { hiddenBuiltins: [first.id, second.id] };
    const saved = field === 'order'
      ? { order: [second.id, first.id, custom.id] } : { hiddenBuiltins: [first.id] };
    let finish!: (response: Response) => void;
    fetchMock.mockResolvedValueOnce(Response.json(catalog))
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(Response.json({ ...catalog, ...latest }));
    if (phase === 'restored') fetchMock.mockResolvedValueOnce(Response.json(catalog));
    fetchMock.mockRejectedValueOnce(new TypeError('offline'));
    await act(async () => { await result.current.refresh(); });
    let write!: Promise<void>;
    await act(async () => {
      write = field === 'order' ? result.current.moveSticker(first.id, 1)
        : result.current.toggleBuiltinHidden(first.id);
    });
    await act(async () => { window.dispatchEvent(new Event('neko:stickers-updated')); });
    const changedIds = field === 'order' ? latest.order : [custom.id];
    expect(result.current.visibleItems.map(item => item.id)).toEqual(changedIds);
    if (phase === 'restored') await act(async () => { window.dispatchEvent(new Event('neko:stickers-updated')); });
    await act(async () => {
      finish(Response.json({ ...catalog, ...saved }));
      await write;
    });
    expect(result.current.loadError).toBeTruthy();
    const expected = phase === 'restored' ? catalog.items.map(item => item.id) : changedIds;
    expect(result.current.visibleItems.map(item => item.id)).toEqual(expected);
    expect(result.current.hiddenBuiltins).toEqual(phase === 'restored' ? [] : latest.hiddenBuiltins ?? []);
  });

  it.each(['order', 'visibility'])('applies confirmed %s when only the other preference changed', async field => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const [builtin, custom] = SAMPLE_ITEMS;
    const moved = { ...catalog, order: [custom.id, builtin.id] };
    const hidden = { ...catalog, hiddenBuiltins: [builtin.id] };
    let finish!: (response: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(Response.json(field === 'order' ? hidden : moved))
      .mockRejectedValueOnce(new TypeError('offline'));
    let write!: Promise<void>;
    await act(async () => {
      write = field === 'order' ? result.current.moveSticker(builtin.id, 1)
        : result.current.toggleBuiltinHidden(builtin.id);
    });
    await act(async () => { window.dispatchEvent(new Event('neko:stickers-updated')); });
    await act(async () => {
      finish(Response.json(field === 'order' ? moved : hidden));
      await write;
    });
    expect(result.current.loadError).toBeTruthy();
    expect(result.current.items.map(item => item.id)).toEqual(moved.order);
    expect(result.current.hiddenBuiltins).toEqual(hidden.hiddenBuiltins);
    expect(result.current.visibleItems).toEqual([custom]);
  });

  it.each(['failed', 'partial', 'restored'])('uses a readable hide confirmation with a %s follow-up read', async phase => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const [builtin, custom] = SAMPLE_ITEMS;
    const saved = { ...catalog, degraded: true, hiddenBuiltinsAvailable: true, hiddenBuiltins: [builtin.id] };
    fetchMock.mockResolvedValueOnce(Response.json(saved));
    if (phase === 'failed') fetchMock.mockRejectedValueOnce(new TypeError('offline'));
    else fetchMock.mockResolvedValueOnce(Response.json({ ...saved, hiddenBuiltins: phase === 'restored' ? [] : [builtin.id] }));
    await act(async () => { await result.current.toggleBuiltinHidden(builtin.id); });
    expect(result.current.visibleItems).toEqual(phase === 'restored' ? SAMPLE_ITEMS : [custom]);
    fetchMock.mockResolvedValueOnce(Response.json(catalog));
    await act(async () => { await expect(result.current.moveSticker(builtin.id, 1)).rejects.toThrow(); });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PUT', 'GET', 'GET']);
  });

  it('keeps the latest GET when an older preference response arrives during editing', async () => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    let finishPut!: (response: Response) => void;
    let finishGet!: (response: Response) => void;
    const current = { ...catalog, items: [SAMPLE_ITEMS[0], { ...SAMPLE_ITEMS[1], label: 'new', description: 'newer' }] };
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finishPut = resolve; }))
      .mockResolvedValueOnce(Response.json(current))
      .mockImplementationOnce(() => new Promise(resolve => { finishGet = resolve; }));
    let write!: Promise<void>;
    await act(async () => { write = result.current.moveSticker(SAMPLE_ITEMS[0].id, 1); });
    await act(async () => { window.dispatchEvent(new Event('neko:stickers-updated')); });
    expect(result.current.items[1]).toMatchObject({ label: 'new', description: 'newer' });
    await act(async () => { finishPut(Response.json({ ...catalog, order: [SAMPLE_ITEMS[1].id, SAMPLE_ITEMS[0].id] })); });
    expect(result.current.items[1]).toMatchObject({ label: 'new', description: 'newer' });
    await act(async () => {
      finishGet(Response.json({ ...current, order: current.items.map(item => item.id).reverse() }));
      await write;
    });
    expect(result.current.items[0]).toMatchObject({ label: 'new', description: 'newer' });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PUT', 'GET', 'GET']);
  });

  it('keeps actions disabled through the notified refresh and uses its result for the next PUT', async () => {
    let receive!: (event: MessageEvent) => void;
    let echo: unknown;
    vi.stubGlobal('BroadcastChannel', class {
      set onmessage(handler: (event: MessageEvent) => void) { receive = handler; }
      postMessage(data: unknown) { echo = data; }
      close() {}
    });
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const first = SAMPLE_ITEMS[0].id;
    const order = [SAMPLE_ITEMS[1].id, first];
    let finish!: (response: Response) => void;
    fetchMock.mockResolvedValueOnce(Response.json({ ...catalog, order }))
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    let write!: Promise<void>;
    await act(async () => { write = result.current.moveSticker(first, 1); });
    expect(result.current.mutating).toBe(true);
    expect(echo).toBeDefined();
    await act(async () => { receive(new MessageEvent('message', { data: echo })); });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(result.current.mutating).toBe(true);
    await act(async () => {
      finish(Response.json({ ...catalog, order, hiddenBuiltins: ['other'] }));
      await write;
    });
    expect(result.current.mutating).toBe(false);
    fetchMock.mockResolvedValueOnce(Response.json({ ...catalog, order, hiddenBuiltins: ['other', first] }))
      .mockRejectedValueOnce(new Error('offline'));
    await act(async () => { await result.current.toggleBuiltinHidden(first); });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PUT', 'GET', 'PUT', 'GET']);
    expect(JSON.parse(fetchMock.mock.calls[3][1]!.body as string).hiddenBuiltins).toEqual(['other', first]);
    expect(result.current.hiddenBuiltins).toEqual(['other', first]);
    expect(result.current.visibleItems.map(item => item.id)).toEqual([SAMPLE_ITEMS[1].id]);
    expect(result.current.mutating).toBe(false);
    fetchMock.mockResolvedValueOnce(Response.json(catalog));
    await act(async () => { receive(new MessageEvent('message', { data: { type: 'updated' } })); });
    expect(result.current.hiddenBuiltins).toEqual([]);
  });

  it('waits for the latest notified catalog after upload without starting a duplicate GET', async () => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const item = { ...SAMPLE_ITEMS[1], id: 'uploaded' };
    let finish!: (response: Response) => void;
    fetchMock.mockResolvedValueOnce(Response.json({ ok: true, item }, { status: 201 }))
      .mockImplementationOnce(pendingCatalog)
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    let write!: Promise<unknown>;
    await act(async () => { write = result.current.uploadSticker(new Blob(['png'])); });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    await act(async () => { window.dispatchEvent(new Event('neko:stickers-updated')); });
    expect(result.current.mutating).toBe(true);
    expect(fetchMock.mock.calls[2][1]?.signal?.aborted).toBe(true);
    await act(async () => {
      finish(Response.json({ ...catalog, items: [...SAMPLE_ITEMS, item] }));
      await write;
    });
    expect(result.current.items[2].id).toBe(item.id);
    expect(result.current.mutating).toBe(false);
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'POST', 'GET', 'GET']);
  });

  it('keeps a confirmed order on timeout and waits for a new GET before allowing further edits', async () => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const { result, fetchMock, catalog } = await setupRecovery('loaded');
    const order = [SAMPLE_ITEMS[1].id, SAMPLE_ITEMS[0].id];
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    fetchMock.mockResolvedValueOnce(Response.json({ ...catalog, order }))
      .mockImplementationOnce(pendingCatalog)
      .mockResolvedValueOnce(Response.json({ ...catalog, order }));
    let write!: Promise<void>;
    await act(async () => { write = result.current.moveSticker(SAMPLE_ITEMS[0].id, 1); });
    expect(result.current.mutating).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
      await write;
    });
    expect(result.current.mutating).toBe(false);
    expect(result.current.items.map(item => item.id)).toEqual(order);
    expect(fetchMock.mock.calls[2][1]?.signal?.aborted).toBe(true);
    await act(async () => {
      await expect(result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id)).rejects.toMatchObject({ code: 'catalog_stale' });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PUT', 'GET', 'GET']);
  });

  it('keeps writes blocked when a recovery GET succeeds with a degraded catalog', async () => {
    const { result, fetchMock, catalog } = await setupRecovery();
    const fallback = { ok: true, degraded: true, items: [SAMPLE_ITEMS[0]], hiddenBuiltins: [] };
    fetchMock.mockResolvedValueOnce(Response.json(fallback))
      .mockResolvedValueOnce(Response.json(fallback))
      .mockResolvedValueOnce(Response.json({ ...catalog, hiddenBuiltins: ['other'] }))
      .mockResolvedValueOnce(Response.json(catalog));
    await act(async () => {
      await expect(result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id)).rejects.toMatchObject({ status: 403 });
    });
    expect(result.current.items).toHaveLength(2);
    await act(async () => {
      await expect(result.current.editSticker(SAMPLE_ITEMS[1].id, { label: 'cat' })).rejects.toMatchObject({ status: 403 });
      await expect(result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id)).rejects.toMatchObject({ status: 403 });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PUT', 'GET', 'GET', 'GET']);
    await act(async () => { await result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id); });
    expect(JSON.parse(fetchMock.mock.calls[5][1]!.body as string).hiddenBuiltins).toEqual(['other', SAMPLE_ITEMS[0].id]);
  });

  it('bounds a stalled read and blocks stale preference writes until a successful GET', async () => {
    const { result, fetchMock, catalog } = await setupRecovery();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    fetchMock.mockImplementationOnce(pendingCatalog);
    let rejected!: Promise<unknown>;
    await act(async () => {
      rejected = result.current.moveSticker(SAMPLE_ITEMS[0].id, 1).catch(error => error);
      await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(fetchMock.mock.calls[2][1]?.signal?.aborted).toBe(true);
    expect(result.current.mutating).toBe(false);
    expect(await rejected).toMatchObject({ code: 'csrf_validation_failed', status: 403 });
    vi.useRealTimers();

    fetchMock.mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(new Response(null, { status: 503 }));
    await act(async () => {
      await expect(result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id)).rejects.toMatchObject({ status: 403 });
      await expect(result.current.moveSticker(SAMPLE_ITEMS[0].id, 1)).rejects.toMatchObject({ status: 403 });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'PUT', 'GET', 'GET', 'GET']);

    fetchMock.mockResolvedValueOnce(Response.json({ ...catalog, hiddenBuiltins: ['other'] }))
      .mockResolvedValueOnce(Response.json(catalog));
    await act(async () => { await result.current.refresh(); });
    await act(async () => { await result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id); });
    expect(JSON.parse(fetchMock.mock.calls[6][1]!.body as string).hiddenBuiltins).toEqual(['other', SAMPLE_ITEMS[0].id]);
  });
});

describe('useCompactToolbarStickers burst merge and non-interrupting queue', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('merges clicks within 1.2s when idle into one batch flush', () => {
    const onOptimisticUpdate = vi.fn();
    const onOptimisticDiscard = vi.fn();
    const onFlushBatch = vi.fn();

    render(
      <HookHarness
        assistantSpeaking={false}
        onOptimisticUpdate={onOptimisticUpdate}
        onOptimisticDiscard={onOptimisticDiscard}
        onFlushBatch={onFlushBatch}
      />,
    );

    fireEvent.click(screen.getByText('send-0'));
    act(() => { vi.advanceTimersByTime(500); });
    fireEvent.click(screen.getByText('send-1'));

    expect(screen.getByTestId('pending-count').textContent).toBe('2');
    expect(onFlushBatch).not.toHaveBeenCalled();

    act(() => { vi.advanceTimersByTime(STICKER_BURST_MERGE_MS + 10); });

    expect(onFlushBatch).toHaveBeenCalledTimes(1);
    const payload = onFlushBatch.mock.calls[0][0];
    expect(payload.items).toHaveLength(2);
    expect(payload.items.map((entry: { id: string }) => entry.id)).toEqual([
      SAMPLE_ITEMS[0].id,
      SAMPLE_ITEMS[1].id,
    ]);
    expect(screen.getByTestId('pending-count').textContent).toBe('0');
  });

  it('queues without interrupting while assistant is speaking, then flushes merged batch after speech ends', () => {
    const onOptimisticUpdate = vi.fn();
    const onOptimisticDiscard = vi.fn();
    const onFlushBatch = vi.fn();

    const { rerender } = render(
      <HookHarness
        assistantSpeaking
        onOptimisticUpdate={onOptimisticUpdate}
        onOptimisticDiscard={onOptimisticDiscard}
        onFlushBatch={onFlushBatch}
      />,
    );

    fireEvent.click(screen.getByText('send-0'));
    fireEvent.click(screen.getByText('send-1'));

    expect(screen.getByTestId('pending-count').textContent).toBe('2');
    expect(screen.getByTestId('waiting-speech').textContent).toBe('yes');

    act(() => { vi.advanceTimersByTime(5000); });
    // Still speaking -> must NOT flush or interrupt
    expect(onFlushBatch).not.toHaveBeenCalled();

    // Assistant finishes speaking (audio_done / turn end)
    rerender(
      <HookHarness
        assistantSpeaking={false}
        onOptimisticUpdate={onOptimisticUpdate}
        onOptimisticDiscard={onOptimisticDiscard}
        onFlushBatch={onFlushBatch}
      />,
    );
    act(() => { vi.advanceTimersByTime(200); });

    expect(onFlushBatch).toHaveBeenCalledTimes(1);
    expect(onFlushBatch.mock.calls[0][0].items).toHaveLength(2);
  });

  it('blocks sends and discards pending burst when voice call activates or character switches', () => {
    const onOptimisticUpdate = vi.fn();
    const onOptimisticDiscard = vi.fn();
    const onFlushBatch = vi.fn();

    const { rerender } = render(
      <HookHarness
        assistantSpeaking={false}
        characterKey="Yui"
        onOptimisticUpdate={onOptimisticUpdate}
        onOptimisticDiscard={onOptimisticDiscard}
        onFlushBatch={onFlushBatch}
      />,
    );

    fireEvent.click(screen.getByText('send-0'));
    expect(screen.getByTestId('pending-count').textContent).toBe('1');

    rerender(
      <HookHarness
        assistantSpeaking={false}
        characterKey="Mika"
        onOptimisticUpdate={onOptimisticUpdate}
        onOptimisticDiscard={onOptimisticDiscard}
        onFlushBatch={onFlushBatch}
      />,
    );
    expect(onOptimisticDiscard).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('pending-count').textContent).toBe('0');
    expect(onFlushBatch).not.toHaveBeenCalled();
  });

  it('flushes pending visit sticker batch immediately when visitRecipient switches', () => {
    const onOptimisticUpdate = vi.fn();
    const onOptimisticDiscard = vi.fn();
    const onFlushBatch = vi.fn();

    const { rerender } = render(
      <HookHarness
        assistantSpeaking={false}
        visitActive
        visitRecipient="to_own"
        onOptimisticUpdate={onOptimisticUpdate}
        onOptimisticDiscard={onOptimisticDiscard}
        onFlushBatch={onFlushBatch}
      />,
    );

    fireEvent.click(screen.getByText('send-0'));
    expect(screen.getByTestId('pending-count').textContent).toBe('1');
    expect(onFlushBatch).not.toHaveBeenCalled();

    rerender(
      <HookHarness
        assistantSpeaking={false}
        visitActive
        visitRecipient="to_guest"
        onOptimisticUpdate={onOptimisticUpdate}
        onOptimisticDiscard={onOptimisticDiscard}
        onFlushBatch={onFlushBatch}
      />,
    );

    expect(onFlushBatch).toHaveBeenCalledTimes(1);
    expect(onFlushBatch.mock.calls[0][0].visitMode).toBe(true);
    expect(onFlushBatch.mock.calls[0][0].items).toHaveLength(1);
    expect(onOptimisticDiscard).not.toHaveBeenCalled();
    expect(screen.getByTestId('pending-count').textContent).toBe('0');
  });
});

describe('CompactStickerPopoverContent views', () => {
  it('renders grid, disables tiles in voice call, and handles inline manage edit + 2-click delete', async () => {
    const onSelectSticker = vi.fn();
    const onEditSticker = vi.fn(async () => SAMPLE_ITEMS[1]);
    const onDeleteSticker = vi.fn(async () => undefined);
    const onMoveSticker = vi.fn(async () => undefined);
    const onToggleBuiltinHidden = vi.fn(async () => undefined);

    const commonProps = {
      items: SAMPLE_ITEMS,
      visibleItems: SAMPLE_ITEMS,
      customCount: 1,
      limits: DEFAULT_STICKER_LIMITS,
      visionAvailable: true,
      loading: false,
      mutating: false,
      loadError: null,
      voiceActive: false,
      visitActive: false,
      pendingCount: 0,
      pendingWaitingSpeech: false,
      notice: null,
      onChangeView: vi.fn(),
      onClearNotice: vi.fn(),
      onRetryLoad: vi.fn(),
      onSelectSticker,
      onFlushPendingNow: vi.fn(),
      onUploadSticker: vi.fn(async () => ({ item: SAMPLE_ITEMS[1], visionStatus: 'ok' })),
      onEditSticker,
      onDeleteSticker,
      onMoveSticker,
      onToggleBuiltinHidden,
      onShowNotice: vi.fn(),
    };

    const { rerender, container } = render(
      <CompactStickerPopoverContent {...commonProps} view="grid" voiceActive />,
    );
    const happyBtn = container.querySelector<HTMLButtonElement>('[data-sticker-id="builtin-cat-happy"]');
    expect(happyBtn?.disabled).toBe(true);

    rerender(<CompactStickerPopoverContent {...commonProps} view="manage" />);
    const customRow = container.querySelector('[data-sticker-manage-id="sticker-11111111-1111-4111-8111-111111111111"]');
    expect(customRow).not.toBeNull();

    // Open inline edit & save
    fireEvent.click(customRow!.querySelector('[data-sticker-manage-action="edit"]')!);
    const labelInput = customRow!.querySelector<HTMLInputElement>('[data-sticker-edit-input="label"]')!;
    fireEvent.change(labelInput, { target: { value: '摸鱼小猫' } });
    fireEvent.click(customRow!.querySelector('[data-sticker-manage-action="save-edit"]')!);
    await waitFor(() => expect(onEditSticker).toHaveBeenCalledWith(SAMPLE_ITEMS[1].id, { label: '摸鱼小猫' }));

    // 2-click delete confirmation
    const delBtn = customRow!.querySelector<HTMLButtonElement>('[data-sticker-manage-action="delete"]')!;
    fireEvent.click(delBtn);
    expect(onDeleteSticker).not.toHaveBeenCalled();
    fireEvent.click(delBtn);
    await waitFor(() => expect(onDeleteSticker).toHaveBeenCalledWith(SAMPLE_ITEMS[1].id));
  });

  function addStickerProps() {
    return {
      items: SAMPLE_ITEMS,
      visibleItems: SAMPLE_ITEMS,
      customCount: 1,
      limits: DEFAULT_STICKER_LIMITS,
      visionAvailable: true,
      loading: false,
      mutating: false,
      loadError: null,
      voiceActive: false,
      visitActive: false,
      pendingCount: 0,
      pendingWaitingSpeech: false,
      notice: null,
      onChangeView: vi.fn(),
      onClearNotice: vi.fn(),
      onRetryLoad: vi.fn(),
      onSelectSticker: vi.fn(),
      onFlushPendingNow: vi.fn(),
      onUploadSticker: vi.fn(async () => ({ item: SAMPLE_ITEMS[1], visionStatus: 'ok' })),
      onEditSticker: vi.fn(async () => SAMPLE_ITEMS[1]),
      onDeleteSticker: vi.fn(async () => undefined),
      onMoveSticker: vi.fn(async () => undefined),
      onToggleBuiltinHidden: vi.fn(async () => undefined),
      onShowNotice: vi.fn(),
    };
  }

  it.each([
    ['label', 'a  b', 'a b'],
    ['label', '「a b」', 'a b'],
    ['label', '(a b)', 'a b'],
    ['label', '(a ', '(a'],
    ['label', '\ufeffa', 'a'],
    ['description', 'a  b', 'a b'],
    ['description', 'a\u00a0\tb', 'a b'],
    ['description', '\ufeffa', 'a'],
  ] as const)('ignores a formatting-only %s draft %s before and after a refresh', (field, value, original) => {
    const props = addStickerProps();
    const item = { ...SAMPLE_ITEMS[1], [field]: original };
    const editor = (current: UserStickerItem) => <CompactStickerPopoverContent {...props}
      view="manage" initialEditId={item.id} items={[current]} />;
    const { container, rerender } = render(editor(item));
    const change = () => {
      const input = screen.getByDisplayValue(original);
      fireEvent.change(input, { target: { value } });
      expect((input as HTMLInputElement).value).toBe(value);
    };
    const save = () => fireEvent.click(container.querySelector('[data-sticker-manage-action="save-edit"]')!);
    change();
    save();
    expect(props.onEditSticker).not.toHaveBeenCalled();
    fireEvent.click(container.querySelector('[data-sticker-manage-action="edit"]')!);
    change();
    rerender(editor({ ...item, [field]: 'new' }));
    expect(screen.getByDisplayValue('new')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
    save();
    expect(props.onEditSticker).not.toHaveBeenCalled();
  });

  it.each([
    ['(a', '(a'],
    ['(a', 'other'],
    ['other', '(a'],
  ])('saves a real bracket change when the catalog label goes from %s to %s', async (original, latest) => {
    const props = addStickerProps();
    const item = SAMPLE_ITEMS[1];
    const editor = (label: string) => <CompactStickerPopoverContent {...props}
      view="manage" initialEditId={item.id} items={[{ ...item, label }]} />;
    const { container, rerender } = render(editor(original));
    fireEvent.change(screen.getByDisplayValue(original), { target: { value: 'a' } });
    rerender(editor(latest));
    expect(screen.getByDisplayValue('a')).toBeTruthy();
    if (latest !== original) expect(screen.getByRole('alert').textContent).toContain(latest);
    await act(async () => { fireEvent.click(container.querySelector('[data-sticker-manage-action="save-edit"]')!); });
    expect(props.onEditSticker).toHaveBeenCalledWith(item.id, { label: 'a' });
  });

  it.each(['label', 'description'] as const)('retires a %s draft once the catalog catches up', async field => {
    const props = addStickerProps();
    const item = SAMPLE_ITEMS[1];
    const other = field === 'label' ? 'description' : 'label';
    const editor = (value: string) => <CompactStickerPopoverContent {...props}
      view="manage" initialEditId={item.id} items={[{ ...item, [field]: value }]} />;
    const { container, rerender } = render(editor(item[field]));
    fireEvent.change(screen.getByDisplayValue(item[field]), { target: { value: 'mine' } });
    rerender(editor('mine'));
    rerender(editor('new'));
    expect(screen.getByDisplayValue('new')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
    fireEvent.change(screen.getByDisplayValue(item[other]), { target: { value: 'edit' } });
    await act(async () => { fireEvent.click(container.querySelector('[data-sticker-manage-action="save-edit"]')!); });
    expect(props.onEditSticker).toHaveBeenCalledWith(item.id, { [other]: 'edit' });
  });

  it.each(['label', 'description'] as const)('keeps new %s input queued before a synced draft is cleared', async field => {
    const props = addStickerProps();
    const item = SAMPLE_ITEMS[1];
    function Editor({ value }: { value: string }) {
      useLayoutEffect(() => {
        // Queue input after the catalog commit but before passive effects run.
        if (value === 'mine') fireEvent.change(screen.getByDisplayValue(value), { target: { value: 'mine2' } });
      }, [value]);
      return <CompactStickerPopoverContent {...props}
        view="manage" initialEditId={item.id} items={[{ ...item, [field]: value }]} />;
    }
    const { container, rerender } = render(<Editor value={item[field]} />);
    fireEvent.change(screen.getByDisplayValue(item[field]), { target: { value: 'mine' } });
    rerender(<Editor value="mine" />);
    expect(screen.getByDisplayValue('mine2')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
    await act(async () => { fireEvent.click(container.querySelector('[data-sticker-manage-action="save-edit"]')!); });
    expect(props.onEditSticker).toHaveBeenCalledWith(item.id, { [field]: 'mine2' });
  });

  it.each(['label', 'description'] as const)('keeps the conflict visible while retyping the original %s', async field => {
    const props = addStickerProps();
    const item = SAMPLE_ITEMS[1];
    const editor = (current: UserStickerItem) => <CompactStickerPopoverContent {...props}
      view="manage" initialEditId={item.id} items={[current]} />;
    const { container, rerender } = render(editor(item));
    const input = screen.getByDisplayValue(item[field]);
    fireEvent.change(input, { target: { value: 'mine' } });
    rerender(editor({ ...item, [field]: 'other' }));
    expect(screen.getByRole('alert').textContent).toContain('other');
    fireEvent.change(input, { target: { value: 'mine2' } });
    expect(screen.getByRole('alert').textContent).toContain('other');
    fireEvent.change(input, { target: { value: item[field] } });
    expect(screen.getByDisplayValue(item[field])).toBe(input);
    expect(screen.getByRole('alert').textContent).toContain('other');
    await act(async () => { fireEvent.click(container.querySelector('[data-sticker-manage-action="save-edit"]')!); });
    expect(props.onEditSticker).toHaveBeenCalledWith(item.id, { [field]: item[field] });
  });

  it('shows a concurrent change to the same field without replacing the draft or submitting untouched fields', () => {
    const props = addStickerProps();
    const item = SAMPLE_ITEMS[1];
    const editor = (items: UserStickerItem[]) => <CompactStickerPopoverContent {...props}
      view="manage" initialEditId={item.id} items={items} />;
    const { container, rerender } = render(editor(SAMPLE_ITEMS));
    fireEvent.change(screen.getByDisplayValue(item.label), { target: { value: 'mine' } });
    rerender(editor([{ ...item, label: 'theirs', description: 'new meaning' }]));
    expect(screen.getByDisplayValue('mine')).toBeTruthy();
    expect(screen.getByDisplayValue('new meaning')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('theirs');
    expect(props.onEditSticker).not.toHaveBeenCalled();
    fireEvent.change(screen.getByDisplayValue('mine'), { target: { value: 'theirs' } });
    expect(screen.queryByRole('alert')).toBeNull();
    fireEvent.click(container.querySelector('[data-sticker-manage-action="save-edit"]')!);
    expect(props.onEditSticker).not.toHaveBeenCalled();
  });

  it.each([
    ['save-edit', 'description', 'label', 'unsaved meaning'],
    ['save-edit', 'label', 'description', 'mine'],
    ['move-down', 'description', 'label', 'unsaved meaning'],
    ['toggle-hidden', 'description', 'label', 'unsaved meaning'],
  ] as const)(
    'after rejected %s, keeps the %s draft and picks up the new %s',
    async (action, edited, other, draft) => {
      const props = addStickerProps();
      const methods: string[] = [];
      const patches: unknown[] = [];
      let rejected = false;
      window.nekoLocalMutationSecurity = {
        getMutationHeaders: () => ({ 'X-CSRF-Token': 'old' }),
        refreshToken: vi.fn(),
      };
      vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => {
        if (init.method !== 'GET') {
          if (init.method === 'PATCH') patches.push(JSON.parse(String(init.body)));
          rejected = true;
          methods.push(init.method!);
          return Response.json({ error_code: 'csrf_validation_failed' }, { status: 403 });
        }
        if (rejected) methods.push('GET');
        const items = rejected ? [SAMPLE_ITEMS[0], { ...SAMPLE_ITEMS[1], [other]: 'new' }] : SAMPLE_ITEMS;
        return Response.json({ ok: true, items });
      });
      function Manager() {
        const stickers = useCompactToolbarStickers({
          enabled: true, popoverOpen: true, assistantSpeaking: false, visitActive: false,
          voiceActive: false, characterKey: 'Yui',
        });
        return <CompactStickerPopoverContent {...props} view="manage" initialEditId={SAMPLE_ITEMS[1].id}
          items={stickers.items} mutating={stickers.mutating} onEditSticker={stickers.editSticker}
          onMoveSticker={stickers.moveSticker} onToggleBuiltinHidden={stickers.toggleBuiltinHidden} />;
      }
      const { container, unmount } = render(<Manager />);
      try {
        const input = await screen.findByDisplayValue(SAMPLE_ITEMS[1][edited]);
        const otherInput = screen.getByDisplayValue(SAMPLE_ITEMS[1][other]);
        fireEvent.change(otherInput, { target: { value: SAMPLE_ITEMS[1][other] + ' ' } });
        fireEvent.change(input, { target: { value: draft } });
        fireEvent.click(container.querySelector(`[data-sticker-manage-action="${action}"]`)!);
        await screen.findByText('Could not verify this request. Please try again.');
        expect(methods).toEqual([action === 'save-edit' ? 'PATCH' : 'PUT', 'GET']);
        expect(screen.getByText('new', { selector: 'span' })).toBeTruthy();
        expect(screen.getByDisplayValue(draft)).toBe(input);
        expect(screen.getByDisplayValue('new')).toBe(otherInput);
        expect(container.querySelector('.compact-sticker-inline-edit [role="alert"]')).toBeNull();
        fireEvent.click(container.querySelector('[data-sticker-manage-action="save-edit"]')!);
        await waitFor(() => expect(methods).toHaveLength(4));
        const patch = { [edited]: draft };
        expect(patches).toEqual(action === 'save-edit' ? [patch, patch] : [patch]);
      } finally {
        unmount();
        delete window.nekoLocalMutationSecurity;
        resetCachedToolbarCsrfTokenForTest();
        vi.unstubAllGlobals();
      }
    },
  );

  it.each([true, false])('explains possible external image analysis even with cached visionAvailable=%s', visionAvailable => {
    const { container } = render(<CompactStickerPopoverContent {...addStickerProps()} view="add" visionAvailable={visionAvailable} />);
    fireEvent.change(container.querySelector('[data-sticker-input="description"]')!, { target: { value: 'My meaning' } });
    expect(screen.getByText(/tag or meaning.*external/i)).toBeTruthy();
  });

  it.each([
    ['ok', '', 'ok', 'auto-captioned'],
    ['manual', 'My meaning', 'ok', 'Added'],
    ['failed', '', 'warn', 'Sticker saved'],
    ['unsupported', '', 'warn', 'Sticker saved'],
    ['unavailable', '  ', 'warn', 'Sticker saved'],
    ['failed', '\u001c\u001d\u001e\u001f\u0085', 'warn', 'Sticker saved'],
    ['unavailable', '\u0085', 'warn', 'Sticker saved'],
    ['failed', '\u200b', 'ok', 'Added'],
    ['unavailable', 'My meaning', 'ok', 'Added'],
    ['unsupported', 'My meaning', 'ok', 'Added'],
    ['failed', 'My meaning', 'ok', 'Added'],
    ['ok', 'My meaning', 'ok', 'Added'],
  ])('reports upload status %s with meaning "%s"', async (visionStatus, description, tone, text) => {
    vi.stubGlobal('URL', Object.assign(class extends URL {}, {
      createObjectURL: () => 'blob:sticker',
      revokeObjectURL: vi.fn(),
    }));
    const props = addStickerProps();
    props.onUploadSticker.mockResolvedValue({ item: SAMPLE_ITEMS[1], visionStatus });
    const { container, unmount } = render(<CompactStickerPopoverContent {...props} view="add" />);
    try {
      const file = new File(['png'], 'cat.png', { type: 'image/png' });
      fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [file] } });
      fireEvent.change(container.querySelector('[data-sticker-input="description"]')!, { target: { value: description } });
      fireEvent.click(container.querySelector('[data-sticker-action="submit-upload"]')!);
      await waitFor(() => expect(props.onShowNotice).toHaveBeenCalledWith(
        tone, expect.stringContaining(text), SAMPLE_ITEMS[1].id,
      ));
      const expectedDescription = tone === 'warn' ? undefined : description.trim() || undefined;
      if (expectedDescription) expect(props.onShowNotice.mock.calls[0][1]).not.toContain('auto-captioned');
      expect(props.onUploadSticker).toHaveBeenCalledWith(file, expect.objectContaining({
        autoDescribe: true, description: expectedDescription,
      }));
      expect(props.onChangeView).toHaveBeenCalledWith('grid');
    } finally {
      unmount();
      vi.unstubAllGlobals();
    }
  });

  it('notifies file picker active state before triggering native chooser and releases on cancel', () => {
    const pickerStates: boolean[] = [];
    const { container } = render(
      <CompactStickerPopoverContent {...addStickerProps()} view="add"
        onFilePickerActiveChange={active => pickerStates.push(active)} />
    );
    const fileInput = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    const clickSpy = vi.spyOn(fileInput, 'click').mockImplementation(() => {});

    fireEvent.click(container.querySelector('[data-sticker-action="pick-file"]')!);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(pickerStates[pickerStates.length - 1]).toBe(true);

    fireEvent(fileInput, new Event('cancel'));
    expect(pickerStates[pickerStates.length - 1]).toBe(false);
    clickSpy.mockRestore();
  });

  it('prevents Enter in sticker short-label input from submitting outer composer form and clears draft on cancel', () => {
    const onOuterSubmit = vi.fn((e: ReactFormEvent) => e.preventDefault());
    const onChangeView = vi.fn();
    const commonProps = {
      items: SAMPLE_ITEMS,
      visibleItems: SAMPLE_ITEMS,
      customCount: 1,
      limits: DEFAULT_STICKER_LIMITS,
      visionAvailable: true,
      loading: false,
      mutating: false,
      loadError: null,
      voiceActive: false,
      visitActive: false,
      pendingCount: 0,
      pendingWaitingSpeech: false,
      notice: null,
      onChangeView,
      onClearNotice: vi.fn(),
      onRetryLoad: vi.fn(),
      onSelectSticker: vi.fn(),
      onFlushPendingNow: vi.fn(),
      onUploadSticker: vi.fn(async () => ({ item: SAMPLE_ITEMS[1], visionStatus: 'ok' })),
      onEditSticker: vi.fn(async () => SAMPLE_ITEMS[1]),
      onDeleteSticker: vi.fn(async () => undefined),
      onMoveSticker: vi.fn(async () => undefined),
      onToggleBuiltinHidden: vi.fn(async () => undefined),
      onShowNotice: vi.fn(),
    };

    const { container, rerender } = render(
      <form onSubmit={onOuterSubmit}>
        <CompactStickerPopoverContent {...commonProps} view="add" />
      </form>,
    );
    const labelInput = container.querySelector<HTMLInputElement>('[data-sticker-input="label"]')!;
    fireEvent.change(labelInput, { target: { value: 'hi ' } });
    // Trailing space preserved while typing multi-word labels
    expect(labelInput.value).toBe('hi ');
    fireEvent.change(labelInput, { target: { value: 'hi cat' } });
    expect(labelInput.value).toBe('hi cat');

    fireEvent.change(labelInput, { target: { value: '😀😁😂😃😄😅😆' } });
    // 6 Unicode code points allowed, 7th clamped
    expect(Array.from(labelInput.value)).toHaveLength(6);
    expect(clampStickerDescription('😀😁😂', 2)).toBe('😀😁');

    const enterEvent = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
    labelInput.dispatchEvent(enterEvent);
    expect(enterEvent.defaultPrevented).toBe(true);
    expect(onOuterSubmit).not.toHaveBeenCalled();

    // Cancel clears draft
    fireEvent.click(screen.getByText('Cancel'));
    expect(onChangeView).toHaveBeenCalledWith('grid');
    rerender(
      <form onSubmit={onOuterSubmit}>
        <CompactStickerPopoverContent {...commonProps} view="add" />
      </form>,
    );
    expect(container.querySelector<HTMLInputElement>('[data-sticker-input="label"]')!.value).toBe('');
  });

  it('rejects truncated HTTP 200 JSON responses instead of wiping catalog or confirming delete', async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => { throw new TypeError('Unexpected end of JSON input'); },
    }));
    vi.stubGlobal('fetch', fetchMock);
    await expect(fetchStickerCatalog('zh-CN')).rejects.toThrow();
    await expect(deleteUserSticker('sticker-1')).rejects.toThrow();
    expect(formatStickerErrorMessage('sticker_limit_reached')).toContain('64');
  });
});
