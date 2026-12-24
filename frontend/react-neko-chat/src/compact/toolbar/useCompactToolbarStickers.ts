// 紧凑聊天条表情包状态与发送编排 hook：
// 1. 拉取并缓存 /api/stickers 目录，监听跨窗口更新事件（含 /emote_maker 一键入库）；
// 2. 提供上传（自动识图）、改标签/含义、删除、调序、隐藏内置；
// 3. 1.2s 连发合并 + 说话期间绝不打断（等上一轮语音生成结束 audio_done / 文字轮结束再合并发送）。
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  DEFAULT_STICKER_LIMITS,
  STICKER_BURST_MERGE_MS,
  STICKER_MAX_CLIENT_BATCH,
  StickerApiError,
  deleteUserSticker,
  fetchStickerCatalog,
  formatStickerErrorMessage,
  getCurrentUiLanguage,
  isUnconfirmedStickerWrite,
  orderStickerItems,
  resolveStickerDisplayLabel,
  subscribeStickersCatalogUpdated,
  updateUserSticker,
  updateUserStickerPreferences,
  uploadUserSticker,
  type StickerSendDescriptor,
  type UserStickerCatalog,
  type UserStickerItem,
  type UserStickerLimits,
} from './compactToolbarStickers';

const CATALOG_RECOVERY_TIMEOUT_MS = 10_000;

type StickerPreferences = Pick<UserStickerCatalog, 'order' | 'hiddenBuiltins'>;

function sameIds(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((id, index) => id === b[index]);
}

function catalogEditIsCurrent(catalogTime: number, patchTime: number): boolean {
  // These responses overlap a single edit. A gap of more than half the safe
  // range (~142,000 years) indicates a corrupt counter reset to wall time.
  // Adjacent increments up to MAX_SAFE_INTEGER still sort normally.
  const delta = Math.max(0, catalogTime) - Math.max(0, patchTime);
  return Math.abs(delta) > Number.MAX_SAFE_INTEGER / 2 ? delta < 0 : delta >= 0;
}

export type StickerBatchFlushPayload = {
  requestId: string;
  messageId: string;
  items: StickerSendDescriptor[];
  visitMode: boolean;
};

export type StickerOptimisticUpdatePayload = {
  requestId: string;
  messageId: string;
  items: StickerSendDescriptor[];
  queuedWhileSpeaking: boolean;
  visitMode: boolean;
};

export type UseCompactToolbarStickersOptions = {
  enabled: boolean;
  popoverOpen: boolean;
  assistantSpeaking: boolean;
  visitActive: boolean;
  visitRecipient?: string;
  voiceActive: boolean;
  characterKey: string;
  onOptimisticUpdate?: (payload: StickerOptimisticUpdatePayload) => void;
  onOptimisticDiscard?: (messageId: string) => void;
  onFlushBatch?: (payload: StickerBatchFlushPayload) => void | Promise<boolean | void>;
};

export type CompactStickerNotice = {
  key: number;
  tone: 'ok' | 'info' | 'warn';
  text: string;
  editStickerId?: string;
};

type PendingBurst = {
  requestId: string;
  messageId: string;
  items: StickerSendDescriptor[];
  visitMode: boolean;
  queuedWhileSpeaking: boolean;
  characterKey: string;
};

function makeStickerRequestId(): string {
  return `sticker-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export function useCompactToolbarStickers({
  enabled,
  popoverOpen,
  assistantSpeaking,
  visitActive,
  visitRecipient = '',
  voiceActive,
  characterKey,
  onOptimisticUpdate,
  onOptimisticDiscard,
  onFlushBatch,
}: UseCompactToolbarStickersOptions) {
  const [items, setItems] = useState<UserStickerItem[]>([]);
  const [partialCustomItems, setPartialCustomItems] = useState<UserStickerItem[] | null>(null);
  const [preferences, setPreferences] = useState<StickerPreferences>({ order: [], hiddenBuiltins: [] });
  const { order, hiddenBuiltins } = preferences;
  const latestPreferencesRef = useRef(preferences);
  const preferenceChangesRef = useRef({ order: 0, hiddenBuiltins: 0 });
  const applyPreferences = useCallback((patch: Partial<StickerPreferences>) => {
    const previous = latestPreferencesRef.current;
    const current = { ...previous, ...patch };
    // Count value changes independently, including a change back to the original value.
    if (patch.order && !sameIds(previous.order, patch.order)) preferenceChangesRef.current.order++;
    if (patch.hiddenBuiltins && !sameIds(previous.hiddenBuiltins, patch.hiddenBuiltins)) {
      preferenceChangesRef.current.hiddenBuiltins++;
    }
    latestPreferencesRef.current = current;
    setPreferences(current);
  }, []);
  const [visionAvailable, setVisionAvailable] = useState(false);
  const [limits, setLimits] = useState<UserStickerLimits>(DEFAULT_STICKER_LIMITS);
  const [loading, setLoading] = useState(false);
  const [catalogRevision, setCatalogRevision] = useState(0);
  const loaded = catalogRevision > 0;
  const [mutating, setMutating] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<CompactStickerNotice | null>(null);
  const [pendingCount, setPendingCount] = useState(0);
  const [pendingWaitingSpeech, setPendingWaitingSpeech] = useState(false);

  const noticeSeqRef = useRef(0);
  const pendingRef = useRef<PendingBurst | null>(null);
  const burstTimerRef = useRef<number | null>(null);
  const assistantSpeakingRef = useRef(assistantSpeaking);
  assistantSpeakingRef.current = assistantSpeaking;
  const visitActiveRef = useRef(visitActive);
  visitActiveRef.current = visitActive;
  const voiceActiveRef = useRef(voiceActive);
  voiceActiveRef.current = voiceActive;
  const characterKeyRef = useRef(characterKey);
  characterKeyRef.current = characterKey;
  const onOptimisticUpdateRef = useRef(onOptimisticUpdate);
  onOptimisticUpdateRef.current = onOptimisticUpdate;
  const onOptimisticDiscardRef = useRef(onOptimisticDiscard);
  onOptimisticDiscardRef.current = onOptimisticDiscard;
  const onFlushBatchRef = useRef(onFlushBatch);
  onFlushBatchRef.current = onFlushBatch;
  const catalogAbortRef = useRef<AbortController | null>(null);
  const catalogRecoveryRef = useRef<{ done: Promise<void>; finish: () => void } | null>(null);
  const staleCatalogRef = useRef<StickerApiError | null>(null);
  const hasCompleteCatalogRef = useRef(false);
  const latestCatalogRevisionRef = useRef(0);

  // Keep the last complete list for management. For sending, a partial read
  // determines custom sticker membership, including newly available stickers.
  const visibleItems = useMemo(() => {
    if (partialCustomItems === null) return items.filter(item => !item.hidden);
    const builtins = items.filter(item => item.kind === 'builtin')
      .map(item => ({ ...item, hidden: hiddenBuiltins.includes(item.id) }));
    return orderStickerItems([...builtins, ...partialCustomItems], order).filter(item => !item.hidden);
  }, [items, order, hiddenBuiltins, partialCustomItems]);
  const visibleItemsRef = useRef<UserStickerItem[] | null>(null);
  useLayoutEffect(() => {
    if (loaded) visibleItemsRef.current = visibleItems;
  }, [loaded, visibleItems]);

  const showNotice = useCallback((tone: CompactStickerNotice['tone'], text: string, editStickerId?: string) => {
    noticeSeqRef.current += 1;
    setNotice({ key: noticeSeqRef.current, tone, text, editStickerId });
  }, []);

  const clearNotice = useCallback(() => setNotice(null), []);

  const applyCatalog = useCallback((catalog: UserStickerCatalog) => {
    // Each readable field replaces only its own snapshot. Keep the previous
    // value for a missing field, including across consecutive partial reads.
    applyPreferences({
      ...(catalog.orderAvailable && { order: catalog.order }),
      ...(catalog.hiddenBuiltinsAvailable && { hiddenBuiltins: catalog.hiddenBuiltins }),
    });
    setPartialCustomItems(catalog.degraded ? catalog.items.filter(item => item.kind === 'custom') : null);
    if (catalog.degraded) {
      staleCatalogRef.current ??= new StickerApiError(
        'manifest_corrupted', formatStickerErrorMessage('manifest_corrupted'), 503,
      );
      // Partial reads can improve the initial display, but never replace a complete catalog.
      if (hasCompleteCatalogRef.current) return;
    } else {
      hasCompleteCatalogRef.current = true;
    }
    setItems(catalog.items);
    setVisionAvailable(catalog.visionAvailable);
    setLimits(catalog.limits);
    latestCatalogRevisionRef.current += 1;
    setCatalogRevision(latestCatalogRevisionRef.current);
    setLoadError(null);
  }, [applyPreferences]);

  const invalidateCatalog = useCallback(() => {
    staleCatalogRef.current ??= new StickerApiError('catalog_stale', formatStickerErrorMessage(), 0);
  }, []);

  const refresh = useCallback(async (opts?: { silent?: boolean }) => {
    if (!enabled) return;
    catalogAbortRef.current?.abort();
    const controller = new AbortController();
    catalogAbortRef.current = controller;
    if (!opts?.silent) setLoading(true);
    try {
      const catalog = await fetchStickerCatalog(getCurrentUiLanguage(), controller.signal);
      if (catalogAbortRef.current !== controller || controller.signal.aborted) return;
      applyCatalog(catalog);
      if (!catalog.degraded) staleCatalogRef.current = null;
    } catch (err) {
      if (controller.signal.aborted) return;
      invalidateCatalog();
      const msg = err instanceof Error ? err.message : '';
      setLoadError(msg || 'Failed to load stickers');
    } finally {
      if (catalogAbortRef.current === controller) {
        catalogAbortRef.current = null;
        setLoading(false);
        catalogRecoveryRef.current?.finish();
      }
    }
  }, [applyCatalog, enabled, invalidateCatalog]);

  useEffect(() => {
    if (!enabled || !popoverOpen) return;
    void refresh({ silent: loaded });
  }, [enabled, loaded, popoverOpen, refresh]);

  useEffect(() => {
    if (!enabled) return undefined;
    return subscribeStickersCatalogUpdated(() => {
      invalidateCatalog();
      void refresh({ silent: true });
    });
  }, [enabled, invalidateCatalog, refresh]);

  useEffect(() => () => {
    catalogAbortRef.current?.abort();
    catalogRecoveryRef.current?.finish();
  }, []);

  const clearBurstTimer = useCallback(() => {
    if (burstTimerRef.current !== null) {
      window.clearTimeout(burstTimerRef.current);
      burstTimerRef.current = null;
    }
  }, []);

  const syncPendingUiState = useCallback(() => {
    const current = pendingRef.current;
    setPendingCount(current ? current.items.length : 0);
    setPendingWaitingSpeech(Boolean(current && current.queuedWhileSpeaking));
  }, []);

  const flushPending = useCallback((options?: { force?: boolean }) => {
    clearBurstTimer();
    const current = pendingRef.current;
    if (!current || current.items.length === 0) {
      pendingRef.current = null;
      syncPendingUiState();
      return false;
    }
    if (!options?.force && !current.visitMode && assistantSpeakingRef.current) {
      current.queuedWhileSpeaking = true;
      syncPendingUiState();
      return false;
    }
    pendingRef.current = null;
    syncPendingUiState();
    const flushFn = onFlushBatchRef.current;
    if (!flushFn) {
      onOptimisticDiscardRef.current?.(current.messageId);
      return false;
    }
    try {
      const result = flushFn({
        requestId: current.requestId,
        messageId: current.messageId,
        items: current.items,
        visitMode: current.visitMode,
      });
      if (result && typeof (result as Promise<boolean | void>).then === 'function') {
        void (result as Promise<boolean | void>).catch(() => {
          onOptimisticDiscardRef.current?.(current.messageId);
        });
      }
    } catch {
      onOptimisticDiscardRef.current?.(current.messageId);
      return false;
    }
    return true;
  }, [clearBurstTimer, syncPendingUiState]);

  const discardPending = useCallback(() => {
    clearBurstTimer();
    const current = pendingRef.current;
    pendingRef.current = null;
    syncPendingUiState();
    if (current) {
      onOptimisticDiscardRef.current?.(current.messageId);
    }
  }, [clearBurstTimer, syncPendingUiState]);

  // 说话刚结束（audio_done / 文本轮收口）时，把期间攒下的贴纸合并成一轮送出（不抢先打断，但说完即发）
  const prevSpeakingRef = useRef(assistantSpeaking);
  useEffect(() => {
    const wasSpeaking = prevSpeakingRef.current;
    prevSpeakingRef.current = assistantSpeaking;
    if (wasSpeaking && !assistantSpeaking && pendingRef.current && !pendingRef.current.visitMode) {
      clearBurstTimer();
      burstTimerRef.current = window.setTimeout(() => {
        burstTimerRef.current = null;
        if (!assistantSpeakingRef.current) {
          flushPending();
        }
      }, 120);
    }
  }, [assistantSpeaking, clearBurstTimer, flushPending]);

  // 角色切换、语音通话激活或模式切换时清掉挂起批次，防止串到别的角色或打断通话
  const prevCharacterRef = useRef(characterKey);
  useEffect(() => {
    if (prevCharacterRef.current !== characterKey) {
      prevCharacterRef.current = characterKey;
      discardPending();
    }
  }, [characterKey, discardPending]);

  useEffect(() => {
    if (voiceActive) {
      discardPending();
    }
  }, [discardPending, voiceActive]);

  const prevVisitRef = useRef(visitActive);
  useEffect(() => {
    if (prevVisitRef.current !== visitActive) {
      prevVisitRef.current = visitActive;
      discardPending();
    }
  }, [discardPending, visitActive]);

  // 串门中切换收件人（发给自家猫 ↔ 发给客人猫）时，先把当前待发批次按原收件人立即送出，避免错发或跨收件人合并
  const prevVisitRecipientRef = useRef(visitRecipient);
  useEffect(() => {
    if (prevVisitRecipientRef.current !== visitRecipient) {
      prevVisitRecipientRef.current = visitRecipient;
      if (pendingRef.current?.visitMode) {
        flushPending();
      }
    }
  }, [flushPending, visitRecipient]);

  useEffect(() => {
    if (!enabled) {
      discardPending();
    }
  }, [discardPending, enabled]);

  useEffect(() => () => {
    clearBurstTimer();
    const pending = pendingRef.current;
    if (pending) {
      pendingRef.current = null;
      onOptimisticDiscardRef.current?.(pending.messageId);
    }
  }, [clearBurstTimer]);

  const queueStickerSend = useCallback((selected: UserStickerItem): boolean => {
    if (voiceActiveRef.current) return false;
    // Resolve stale clicks against the same list as the grid. Once queued,
    // descriptors keep the text that was visible at click time.
    const visible = visibleItemsRef.current;
    const item = visible ? visible.find(entry => entry.id === selected.id) : selected;
    if (!item || item.hidden) return false;
    const descriptor: StickerSendDescriptor = {
      id: item.id,
      url: item.url,
      label: resolveStickerDisplayLabel(item),
      description: item.description || resolveStickerDisplayLabel(item),
      animated: item.animated,
    };
    const isVisit = visitActiveRef.current;
    const isSpeakingNow = !isVisit && assistantSpeakingRef.current;

    let current = pendingRef.current;
    if (current && (current.visitMode !== isVisit || current.characterKey !== characterKeyRef.current)) {
      discardPending();
      current = null;
    }
    if (current && current.items.length >= STICKER_MAX_CLIENT_BATCH) {
      if (!isSpeakingNow) {
        flushPending();
        current = null;
      } else {
        // 说话排队已达单批上限 16 张，不再继续堆叠
        return false;
      }
    }
    if (!current) {
      const requestId = makeStickerRequestId();
      current = {
        requestId,
        messageId: `${isVisit ? 'visit-local-' : 'user-sticker-'}${requestId}`,
        items: [],
        visitMode: isVisit,
        queuedWhileSpeaking: isSpeakingNow,
        characterKey: characterKeyRef.current,
      };
      pendingRef.current = current;
    }
    current.items = [...current.items, descriptor];
    current.queuedWhileSpeaking = isSpeakingNow;
    syncPendingUiState();

    onOptimisticUpdateRef.current?.({
      requestId: current.requestId,
      messageId: current.messageId,
      items: current.items,
      queuedWhileSpeaking: isSpeakingNow,
      visitMode: isVisit,
    });

    clearBurstTimer();
    if (!isSpeakingNow) {
      burstTimerRef.current = window.setTimeout(() => {
        burstTimerRef.current = null;
        flushPending();
      }, STICKER_BURST_MERGE_MS);
    }
    return true;
  }, [clearBurstTimer, discardPending, flushPending, syncPendingUiState]);

  // Only the latest GET finishes recovery. A cross-window refresh may replace
  // the request, but it must not restart the deadline or unlock stale lists.
  const recoverCatalog = useCallback(async (mode: 'wait' | 'reload') => {
    if (!enabled || (mode === 'wait' && !catalogAbortRef.current)) return;
    if (catalogRecoveryRef.current) return catalogRecoveryRef.current.done;
    let finish!: () => void;
    const done = new Promise<void>(resolve => {
      const timer = window.setTimeout(() => {
        catalogAbortRef.current?.abort();
        finish();
      }, CATALOG_RECOVERY_TIMEOUT_MS);
      finish = () => {
        window.clearTimeout(timer);
        catalogRecoveryRef.current = null;
        resolve();
      };
    });
    catalogRecoveryRef.current = { done, finish };
    if (mode === 'reload') void refresh({ silent: true });
    return done;
  }, [enabled, refresh]);

  const uploadSticker = useCallback(async (
    file: Blob,
    options: { filename?: string; label?: string; description?: string; autoDescribe?: boolean } = {},
  ) => {
    setMutating(true);
    try {
      const result = await uploadUserSticker(file, {
        ...options,
        language: getCurrentUiLanguage(),
      });
      await recoverCatalog('wait');
      return result;
    } finally {
      setMutating(false);
    }
  }, [recoverCatalog]);

  const runCatalogUpdate = useCallback(async <T,>(update: (beforeSend: () => void) => Promise<T>): Promise<T> => {
    // A silent GET already in flight when an action was clicked can replace the
    // rendered catalog without replacing its controller while the token loads.
    const read = catalogAbortRef.current;
    const ensureCurrent = () => {
      if (staleCatalogRef.current) throw staleCatalogRef.current;
      if (catalogRevision !== latestCatalogRevisionRef.current || read !== catalogAbortRef.current || read?.signal.aborted) {
        throw new StickerApiError('catalog_stale', formatStickerErrorMessage(), 0);
      }
    };
    let dispatched = false;
    setMutating(true);
    try {
      ensureCurrent();
      const result = await update(() => {
        // A DELETE can reach this guard again after an explicit CSRF rejection.
        dispatched = false;
        ensureCurrent();
        dispatched = true;
      });
      // The success notification already started a GET. Keep controls disabled
      // until it settles, without restarting it or failing a confirmed write.
      await recoverCatalog('wait');
      return result;
    } catch (error) {
      if (error instanceof StickerApiError && (
        (error.status === 403 && error.code === 'csrf_validation_failed')
        || error.code === 'manifest_corrupted'
        || (error.code === 'catalog_stale' && staleCatalogRef.current)
      )) {
        staleCatalogRef.current = error;
      } else if (dispatched && isUnconfirmedStickerWrite(error)) {
        // A lost or unreadable confirmation can follow a committed write. Read
        // back the catalog before accepting another change, never replay.
        invalidateCatalog();
      } else {
        throw error;
      }
      await recoverCatalog('reload');
      throw error;
    } finally {
      setMutating(false);
    }
  }, [catalogRevision, invalidateCatalog, recoverCatalog]);

  const editSticker = useCallback(async (
    stickerId: string,
    patch: { label?: string; description?: string },
  ) => runCatalogUpdate(async beforeSend => {
    const updated = await updateUserSticker(stickerId, patch, beforeSend);
    const refreshed = catalogRevision !== latestCatalogRevisionRef.current;
    const reconcile = (entry: UserStickerItem, checkTime: boolean) => {
      if (entry.id !== stickerId) return entry;
      if (checkTime && catalogEditIsCurrent(entry.updatedAt, updated.updatedAt)) return entry;
      return updated;
    };
    setItems(prev => prev.map(entry => reconcile(entry, refreshed)));
    // A partial read does not advance the management revision. Compare its
    // timestamp independently and never reinsert an unreadable sticker.
    setPartialCustomItems(prev => prev?.map(entry => reconcile(entry, true)) ?? null);
    return updated;
  }), [catalogRevision, runCatalogUpdate]);

  const removeSticker = useCallback(async (stickerId: string) => (
    runCatalogUpdate(async beforeSend => {
      await deleteUserSticker(stickerId, beforeSend);
      setItems(prev => prev.filter(entry => entry.id !== stickerId));
      setPartialCustomItems(prev => prev?.filter(entry => entry.id !== stickerId) ?? null);
      applyPreferences({ order: latestPreferencesRef.current.order.filter(sid => sid !== stickerId) });
    })
  ), [applyPreferences, runCatalogUpdate]);

  const savePreferences = useCallback(async (patch: Partial<StickerPreferences>) => {
    const before = { ...preferenceChangesRef.current };
    const { saved, atConfirmation } = await runCatalogUpdate(async beforeSend => {
      const saved = await updateUserStickerPreferences(patch, beforeSend);
      return { saved, atConfirmation: latestPreferencesRef.current };
    });
    if (!staleCatalogRef.current) return;
    // An unchanged read during PUT is harmless. After confirmation any readable
    // field wins, even if its fresh array contains the original IDs.
    const latest = latestPreferencesRef.current;
    const changes = preferenceChangesRef.current;
    if (patch.order && saved.orderAvailable && latest.order === atConfirmation.order && changes.order === before.order) {
      applyPreferences({ order: saved.order });
      setItems(prev => orderStickerItems(prev, saved.order));
    }
    if (patch.hiddenBuiltins && saved.hiddenBuiltinsAvailable &&
        latest.hiddenBuiltins === atConfirmation.hiddenBuiltins && changes.hiddenBuiltins === before.hiddenBuiltins) {
      applyPreferences({ hiddenBuiltins: saved.hiddenBuiltins });
      setItems(prev => prev.map(item => item.kind === 'builtin'
        ? { ...item, hidden: saved.hiddenBuiltins.includes(item.id) }
        : item));
    }
  }, [applyPreferences, runCatalogUpdate]);

  const moveSticker = useCallback(async (stickerId: string, delta: -1 | 1) => {
    const currentOrder = order.length > 0 ? [...order] : items.map(entry => entry.id);
    const index = currentOrder.indexOf(stickerId);
    const target = index + delta;
    if (index < 0 || target < 0 || target >= currentOrder.length) return;
    const nextOrder = [...currentOrder];
    const [moved] = nextOrder.splice(index, 1);
    nextOrder.splice(target, 0, moved);
    await savePreferences({ order: nextOrder });
  }, [items, order, savePreferences]);

  const toggleBuiltinHidden = useCallback(async (stickerId: string) => {
    const isHidden = hiddenBuiltins.includes(stickerId);
    const nextHidden = isHidden
      ? hiddenBuiltins.filter(sid => sid !== stickerId)
      : [...hiddenBuiltins, stickerId];
    await savePreferences({ hiddenBuiltins: nextHidden });
  }, [hiddenBuiltins, savePreferences]);

  const customCount = useMemo(
    () => items.filter(item => item.kind === 'custom').length,
    [items],
  );

  return {
    items,
    visibleItems,
    customCount,
    hiddenBuiltins,
    visionAvailable,
    limits,
    loading,
    loaded,
    mutating,
    loadError,
    notice,
    pendingCount,
    pendingWaitingSpeech,
    showNotice,
    clearNotice,
    refresh,
    queueStickerSend,
    flushPending,
    discardPending,
    uploadSticker,
    editSticker,
    removeSticker,
    moveSticker,
    toggleBuiltinHidden,
  };
}
