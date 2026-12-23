import type { FormEvent as ReactFormEvent } from 'react';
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

  async function setupRecovery(degraded = false) {
    window.nekoLocalMutationSecurity = {
      getMutationHeaders: () => ({ 'X-CSRF-Token': 'token' }),
      refreshToken: vi.fn(),
    };
    const catalog = { ok: true, items: SAMPLE_ITEMS };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json(degraded ? { ok: true, items: [SAMPLE_ITEMS[0]], degraded } : catalog));
    if (!degraded) {
      fetchMock.mockResolvedValueOnce(Response.json({ error_code: 'csrf_validation_failed' }, { status: 403 }));
    }
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useCompactToolbarStickers({
      enabled: true, popoverOpen: false, assistantSpeaking: false, visitActive: false,
      voiceActive: false, characterKey: 'Yui',
    }));
    await act(async () => { await result.current.refresh(); });
    return { result, fetchMock, catalog };
  }

  it('waits for a replacement catalog when another window supersedes the recovery GET', async () => {
    const { result, fetchMock, catalog } = await setupRecovery();
    let finish!: (response: Response) => void;
    fetchMock.mockImplementationOnce((_url, init) => new Promise((_resolve, reject) => {
      init!.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    })).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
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
    const { result, fetchMock, catalog } = await setupRecovery(true);
    expect(result.current.items.map(item => item.id)).toEqual([SAMPLE_ITEMS[0].id]);
    fetchMock.mockResolvedValueOnce(Response.json({ ...catalog, hiddenBuiltins: ['other'] }));
    await act(async () => {
      await expect(result.current.toggleBuiltinHidden(SAMPLE_ITEMS[0].id)).rejects.toMatchObject({ code: 'manifest_corrupted' });
    });
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(['GET', 'GET']);
    expect(result.current.hiddenBuiltins).toEqual(['other']);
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
    let signal!: AbortSignal;
    fetchMock.mockImplementationOnce((_url, init) => new Promise((_resolve, reject) => {
      signal = init!.signal!;
      signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    }));
    let rejected!: Promise<unknown>;
    await act(async () => {
      rejected = result.current.moveSticker(SAMPLE_ITEMS[0].id, 1).catch(error => error);
      await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(signal.aborted).toBe(true);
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

  it.each(['save-edit', 'move-down', 'toggle-hidden'])(
    'refreshes the catalog and keeps the edit draft after a rejected %s',
    async action => {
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
        const items = rejected ? [SAMPLE_ITEMS[0], { ...SAMPLE_ITEMS[1], label: 'new' }] : SAMPLE_ITEMS;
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
        const input = await screen.findByDisplayValue(SAMPLE_ITEMS[1].description);
        fireEvent.change(input, { target: { value: 'unsaved meaning' } });
        fireEvent.click(container.querySelector(`[data-sticker-manage-action="${action}"]`)!);
        await screen.findByText('Could not verify this request. Please try again.');
        expect(methods).toEqual([action === 'save-edit' ? 'PATCH' : 'PUT', 'GET']);
        expect(screen.getByText('new')).toBeTruthy();
        expect(screen.getByDisplayValue('unsaved meaning')).toBe(input);
        expect(screen.getByDisplayValue('new')).toBeTruthy();
        fireEvent.click(container.querySelector('[data-sticker-manage-action="save-edit"]')!);
        await waitFor(() => expect(methods).toHaveLength(4));
        const patch = { description: 'unsaved meaning' };
        expect(patches).toEqual(action === 'save-edit' ? [patch, patch] : [patch]);
      } finally {
        unmount();
        delete window.nekoLocalMutationSecurity;
        resetCachedToolbarCsrfTokenForTest();
        vi.unstubAllGlobals();
      }
    },
  );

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
