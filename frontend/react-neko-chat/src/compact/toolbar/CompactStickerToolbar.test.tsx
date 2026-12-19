import type { FormEvent as ReactFormEvent } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CompactStickerPopoverContent } from './CompactStickerPopover';
import {
  DEFAULT_STICKER_LIMITS,
  STICKER_BURST_MERGE_MS,
  clampStickerDescription,
  clampStickerLabel,
  deleteUserSticker,
  fetchStickerCatalog,
  formatStickerErrorMessage,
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
    await waitFor(() => expect(onEditSticker).toHaveBeenCalledTimes(1));

    // 2-click delete confirmation
    const delBtn = customRow!.querySelector<HTMLButtonElement>('[data-sticker-manage-action="delete"]')!;
    fireEvent.click(delBtn);
    expect(onDeleteSticker).not.toHaveBeenCalled();
    fireEvent.click(delBtn);
    await waitFor(() => expect(onDeleteSticker).toHaveBeenCalledWith(SAMPLE_ITEMS[1].id));
  });

  it('notifies file picker active state before triggering native chooser and releases on cancel', () => {
    const pickerStates: boolean[] = [];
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
      onSelectSticker: vi.fn(),
      onFlushPendingNow: vi.fn(),
      onUploadSticker: vi.fn(async () => ({ item: SAMPLE_ITEMS[1], visionStatus: 'ok' })),
      onEditSticker: vi.fn(async () => SAMPLE_ITEMS[1]),
      onDeleteSticker: vi.fn(async () => undefined),
      onMoveSticker: vi.fn(async () => undefined),
      onToggleBuiltinHidden: vi.fn(async () => undefined),
      onShowNotice: vi.fn(),
      onFilePickerActiveChange: (active: boolean) => pickerStates.push(active),
    };

    const { container } = render(<CompactStickerPopoverContent {...commonProps} view="add" />);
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
