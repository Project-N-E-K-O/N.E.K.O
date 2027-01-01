import {
  useState,
  useEffect,
  useMemo,
  useRef,
  useCallback,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import {
  COMPACT_EXPORT_SELECTION_LIMIT,
  isCompactExportMessageSelectable,
  type CompactExportActionRequest,
  type CompactExportPreviewResult,
} from '../../messages/ExportHistoryPanel';
import { i18n } from '../../i18n';
import type { ChatMessage, ChatWindowSchemaProps } from '../../message-schema';
import { COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS } from '../constants';

type CompactInlineExportBridge = {
  buildCompactInlinePreview?: (request: CompactExportActionRequest) => Promise<CompactExportPreviewResult> | CompactExportPreviewResult;
  copyCompactInlineSelection?: (request: CompactExportActionRequest) => Promise<void> | void;
  downloadCompactInlineSelection?: (request: CompactExportActionRequest) => Promise<void> | void;
};

const COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY = 'neko.reactChatWindow.compactExportHistoryOpen';
// ⚠️ 'neko.experiment.compactHistoryDefault' 是已退役的「历史首启默认」A/B 分组 key（退役记录见
// utils/token_tracker.py 的已退役实验清单）：存量用户 localStorage 里仍残留 'open'/'closed' 值，
// 只停读写、不清理（保留取证窗口），勿把该 key 名挪作他用。

function readPersistedCompactExportHistoryOpen(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    const persisted = window.localStorage?.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY);
    if (persisted !== null) return persisted === 'true';
    // 无显式偏好：一律折叠（原「历史首启默认」A/B 已退役，closed 即最终默认；用户手动展开写入偏好后照旧恢复）。
    return false;
  } catch {
    return false;
  }
}

function persistCompactExportHistoryOpen(open: boolean) {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage?.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, open ? 'true' : 'false');
  } catch {
    // localStorage can be unavailable in restricted hosts; keep the in-memory state.
  }
}

type CompactHistoryOptions = {
  messages: ChatMessage[];
  compactHistoryOpenRequest: ChatWindowSchemaProps['compactHistoryOpenRequest'];
  isMessageHidden: (message: ChatMessage) => boolean;
  theaterActive: boolean;
  isCompactSurface: boolean;
};

export function useCompactHistory({
  messages,
  compactHistoryOpenRequest,
  isMessageHidden,
  theaterActive,
  isCompactSurface,
}: CompactHistoryOptions) {
  // 快照一次再复用：open/mounted 必须来自同一次持久化读取，单读单源避免后续给初始化引入副作用时，
  // 两个 useState 各算一次导致 open/mounted 分裂初态。无偏好一律折叠（「历史首启默认」A/B 已退役）。
  const [initialCompactExportHistoryOpen] = useState(readPersistedCompactExportHistoryOpen);
  const [compactExportHistoryOpen, setCompactExportHistoryOpen] = useState(initialCompactExportHistoryOpen);
  const [compactExportHistoryMounted, setCompactExportHistoryMounted] = useState(initialCompactExportHistoryOpen);
  const [compactExportHistoryClosingMessages, setCompactExportHistoryClosingMessages] = useState<ChatMessage[] | null>(null);
  const [compactExportControlsOpen, setCompactExportControlsOpen] = useState(false);
  const [compactExportPreviewOpen, setCompactExportPreviewOpen] = useState(false);
  const [compactExportSelectedIds, setCompactExportSelectedIds] = useState<Set<string>>(() => new Set());
  const [compactExportAutoScrollToBottom, setCompactExportAutoScrollToBottom] = useState(true);
  const [scrollToBottomRequestId, setScrollToBottomRequestId] = useState(0);
  const compactExportHistoryGeometryStateRef = useRef<{ mounted: boolean; open: boolean } | null>(null);
  const theaterHistoryRestoreRef = useRef<{ open: boolean; mounted: boolean } | null>(null);
  const compactHistoryVisibilitySuppressClickRef = useRef(false);
  const compactExportHistoryUnmountTimerRef = useRef<number | null>(null);
  const lastCompactHistoryOpenRequestIdRef = useRef('');

  const compactExportControlsVisible = compactExportHistoryOpen && compactExportControlsOpen;
  const compactExportHistoryToggleLabel = compactExportHistoryOpen
    ? i18n('chat.compactHistoryHandleClose', 'Hide chat history')
    : i18n('chat.compactHistoryHandleOpen', 'Show chat history');
  const compactExportControlsButtonLabel = i18n(
    'chat.compactHistoryExport',
    'Export conversation history',
  );

  const compactExportSelectedCount = compactExportSelectedIds.size;
  const compactExportSelectableMessages = useMemo(
    () => messages.filter(message => !isMessageHidden(message) && isCompactExportMessageSelectable(message)),
    [messages, isMessageHidden],
  );
  const compactExportSelectableIds = useMemo(
    () => new Set(compactExportSelectableMessages.map(message => message.id)),
    [compactExportSelectableMessages],
  );
  const compactExportSelectableCount = compactExportSelectableMessages.length;
  const clearCompactExportHistoryUnmountTimer = useCallback(() => {
    if (compactExportHistoryUnmountTimerRef.current === null) return;
    window.clearTimeout(compactExportHistoryUnmountTimerRef.current);
    compactExportHistoryUnmountTimerRef.current = null;
  }, []);
  const requestScrollToBottom = useCallback(() => {
    // 上翻和打开历史或发送可能被 React 合并，即使跟随开关最终没变也要执行这次回底。
    setCompactExportAutoScrollToBottom(true);
    setScrollToBottomRequestId(id => id + 1);
  }, []);
  const openCompactExportHistory = useCallback((opts?: { persist?: boolean }) => {
    clearCompactExportHistoryUnmountTimer();
    setCompactExportHistoryClosingMessages(null);
    setCompactExportHistoryMounted(true);
    setCompactExportHistoryOpen(true);
    if (opts?.persist !== false) persistCompactExportHistoryOpen(true);
    requestScrollToBottom();
  }, [clearCompactExportHistoryUnmountTimer, requestScrollToBottom]);
  // persist=false：只播收回动画、不把「历史区关闭」写进持久化偏好。折叠（minimize）时用，
  // 这样 minimize→恢复后历史区按折叠前状态重新打开，而不是把临时折叠误当成偏好变更。
  // 显式关闭（点蓝条/handle）仍默认 persist=true，正常写偏好。
  const closeCompactExportHistory = useCallback((opts?: { persist?: boolean }) => {
    const persist = opts?.persist !== false;
    clearCompactExportHistoryUnmountTimer();
    setCompactExportHistoryClosingMessages(messages);
    setCompactExportHistoryOpen(false);
    if (persist) persistCompactExportHistoryOpen(false);
    setCompactExportPreviewOpen(false);
    compactExportHistoryUnmountTimerRef.current = window.setTimeout(() => {
      setCompactExportHistoryMounted(false);
      setCompactExportHistoryClosingMessages(null);
      compactExportHistoryUnmountTimerRef.current = null;
    }, COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS);
  }, [clearCompactExportHistoryUnmountTimer, messages]);

  useEffect(() => {
    if (theaterActive) {
      if (!theaterHistoryRestoreRef.current) {
        theaterHistoryRestoreRef.current = {
          open: compactExportHistoryOpen,
          mounted: compactExportHistoryMounted,
        };
      }
      setCompactExportControlsOpen(false);
      setCompactExportPreviewOpen(false);
      openCompactExportHistory({ persist: false });
      return;
    }
    const previous = theaterHistoryRestoreRef.current;
    if (!previous) return;
    theaterHistoryRestoreRef.current = null;
    if (previous.open) openCompactExportHistory({ persist: false });
    else closeCompactExportHistory({ persist: false });
  }, [theaterActive]);

  useEffect(() => {
    if (!isCompactSurface) {
      compactExportHistoryGeometryStateRef.current = null;
      return;
    }
    const previous = compactExportHistoryGeometryStateRef.current;
    compactExportHistoryGeometryStateRef.current = {
      mounted: compactExportHistoryMounted,
      open: compactExportHistoryOpen,
    };
    if (!previous) return;
    if (
      previous.mounted === compactExportHistoryMounted
      && previous.open === compactExportHistoryOpen
    ) {
      return;
    }
    window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
  }, [compactExportHistoryMounted, compactExportHistoryOpen, isCompactSurface]);

  useEffect(() => {
    const request = compactHistoryOpenRequest;
    if (!request || !request.id || request.id === lastCompactHistoryOpenRequestIdRef.current) return;
    lastCompactHistoryOpenRequestIdRef.current = request.id;
    if (request.open) {
      // 教程演示历史区只临时展开，不写用户偏好（与 close 对称）——演示动作不该变成用户的持久化选择。
      openCompactExportHistory({ persist: false });
      return;
    }
    if (theaterActive) return;
    closeCompactExportHistory({ persist: false });
  }, [closeCompactExportHistory, compactHistoryOpenRequest, openCompactExportHistory, theaterActive]);

  useEffect(() => () => {
    clearCompactExportHistoryUnmountTimer();
  }, [clearCompactExportHistoryUnmountTimer]);

  const handleCompactHistoryVisibilityToggle = useCallback(() => {
    if (theaterActive) return;
    if (compactExportHistoryOpen) {
      closeCompactExportHistory();
      return;
    }
    openCompactExportHistory();
  }, [closeCompactExportHistory, compactExportHistoryOpen, openCompactExportHistory, theaterActive]);
  const handleCompactHistoryVisibilityPress = useCallback((event: ReactPointerEvent<HTMLButtonElement>) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    compactHistoryVisibilitySuppressClickRef.current = true;
    handleCompactHistoryVisibilityToggle();
  }, [handleCompactHistoryVisibilityToggle]);
  const handleCompactHistoryVisibilityClick = useCallback((event: ReactMouseEvent<HTMLButtonElement>) => {
    if (compactHistoryVisibilitySuppressClickRef.current) {
      compactHistoryVisibilitySuppressClickRef.current = false;
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    handleCompactHistoryVisibilityToggle();
  }, [handleCompactHistoryVisibilityToggle]);
  const handleCompactHistoryVisibilityPointerCancel = useCallback(() => {
    compactHistoryVisibilitySuppressClickRef.current = false;
  }, []);
  const handleCompactExportControlsToggle = useCallback(() => {
    if (!compactExportHistoryOpen) {
      openCompactExportHistory();
      setCompactExportControlsOpen(true);
      return;
    }
    if (compactExportPreviewOpen) {
      setCompactExportPreviewOpen(false);
      setCompactExportControlsOpen(true);
      return;
    }
    setCompactExportControlsOpen((open) => {
      if (open) {
        setCompactExportSelectedIds(prev => (prev.size === 0 ? prev : new Set()));
      }
      return !open;
    });
  }, [compactExportHistoryOpen, compactExportPreviewOpen, openCompactExportHistory]);
  const handleCompactExportToggleMessage = useCallback((messageId: string) => {
    if (!compactExportSelectableIds.has(messageId)) return;
    setCompactExportSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(messageId)) {
        next.delete(messageId);
      } else {
        if (next.size >= COMPACT_EXPORT_SELECTION_LIMIT) return prev;
        next.add(messageId);
      }
      return next;
    });
  }, [compactExportSelectableIds]);
  const handleCompactExportSelectAll = useCallback(() => {
    setCompactExportSelectedIds(new Set(
      compactExportSelectableMessages
        .slice(0, COMPACT_EXPORT_SELECTION_LIMIT)
        .map(message => message.id),
    ));
  }, [compactExportSelectableMessages]);
  const handleCompactExportClearSelection = useCallback(() => {
    setCompactExportSelectedIds(prev => (prev.size === 0 ? prev : new Set()));
  }, []);
  const handleCompactExportInvertSelection = useCallback(() => {
    setCompactExportSelectedIds((prev) => {
      const next = new Set<string>();
      for (const message of compactExportSelectableMessages) {
        if (prev.has(message.id)) continue;
        if (next.size >= COMPACT_EXPORT_SELECTION_LIMIT) break;
        next.add(message.id);
      }
      return next;
    });
  }, [compactExportSelectableMessages]);
  const handleCompactExportPreviewRequest = useCallback(() => {
    setCompactExportPreviewOpen(true);
  }, []);
  const handleCompactExportPreviewClose = useCallback(() => {
    setCompactExportPreviewOpen(false);
  }, []);
  const handleCompactInlineBuildPreview = useCallback(async (
    request: CompactExportActionRequest,
  ): Promise<CompactExportPreviewResult> => {
    if (request.messageIds.length <= 0) return { previewKind: 'empty' };
    const exportBridge = (window as typeof window & {
      appChatExport?: CompactInlineExportBridge;
    }).appChatExport;
    if (typeof exportBridge?.buildCompactInlinePreview !== 'function') {
      throw new Error(i18n('chat.exportPreviewFailed', 'Failed to build the preview.'));
    }
    return exportBridge.buildCompactInlinePreview(request);
  }, []);
  const handleCompactInlineExportAction = useCallback(async (
    request: CompactExportActionRequest,
    action: 'copy' | 'download',
  ) => {
    if (request.messageIds.length <= 0) return;
    const exportBridge = (window as typeof window & {
      appChatExport?: CompactInlineExportBridge;
      showStatusToast?: (message: string, duration?: number) => void;
    }).appChatExport;
    const method = action === 'copy'
      ? exportBridge?.copyCompactInlineSelection
      : exportBridge?.downloadCompactInlineSelection;
    if (typeof method !== 'function') {
      (window as typeof window & { showStatusToast?: (message: string, duration?: number) => void })
        .showStatusToast?.(i18n('chat.exportPreviewFailed', 'Failed to build the preview.'), 3000);
      return;
    }
    await method(request);
  }, []);
  const handleCompactInlineCopyExport = useCallback((request: CompactExportActionRequest) => (
    handleCompactInlineExportAction(request, 'copy')
  ), [handleCompactInlineExportAction]);
  const handleCompactInlineDownloadExport = useCallback((request: CompactExportActionRequest) => (
    handleCompactInlineExportAction(request, 'download')
  ), [handleCompactInlineExportAction]);

  useEffect(() => {
    if (isCompactSurface) return;
    setCompactExportPreviewOpen(false);
    setCompactExportSelectedIds(prev => (prev.size === 0 ? prev : new Set()));
    setCompactExportAutoScrollToBottom(true);
    setCompactExportControlsOpen(false);
  }, [isCompactSurface]);

  useEffect(() => {
    if (!compactExportHistoryOpen) return;
    if (messages.length > 0) return;
    setCompactExportPreviewOpen(false);
    setCompactExportSelectedIds(current => (current.size === 0 ? current : new Set()));
  }, [compactExportHistoryOpen, messages.length]);

  useEffect(() => {
    if (compactExportSelectedIds.size === 0) return;
    let changed = false;
    const next = new Set<string>();
    compactExportSelectedIds.forEach((id) => {
      if (compactExportSelectableIds.has(id)) {
        next.add(id);
      } else {
        changed = true;
      }
    });
    if (changed) {
      setCompactExportSelectedIds(next);
    }
  }, [compactExportSelectedIds, compactExportSelectableIds]);

  function restoreCompactExportHistoryToBottomForOutgoingMessage() {
    if (compactExportHistoryOpen) requestScrollToBottom();
  }

  const resetCompactExportControls = useCallback(() => {
    setCompactExportControlsOpen(false);
    setCompactExportPreviewOpen(false);
  }, []);

  return {
    compactExportHistoryOpen,
    compactExportHistoryMounted,
    compactExportHistoryClosingMessages,
    compactExportControlsVisible,
    compactExportControlsButtonLabel,
    compactExportHistoryToggleLabel,
    openCompactExportHistory,
    closeCompactExportHistory,
    resetCompactExportControls,
    handleCompactExportControlsToggle,
    restoreCompactExportHistoryToBottomForOutgoingMessage,
    handleCompactHistoryVisibilityPress,
    handleCompactHistoryVisibilityClick,
    handleCompactHistoryVisibilityPointerCancel,
    panelProps: {
      selectedIds: compactExportSelectedIds,
      selectedCount: compactExportSelectedCount,
      selectableCount: compactExportSelectableCount,
      autoScrollToBottom: compactExportAutoScrollToBottom,
      scrollToBottomRequestId,
      previewOpen: compactExportPreviewOpen,
      controlsOpen: compactExportControlsOpen,
      onAutoScrollToBottomChange: setCompactExportAutoScrollToBottom,
      onToggleMessage: handleCompactExportToggleMessage,
      onSelectAll: handleCompactExportSelectAll,
      onClearSelection: handleCompactExportClearSelection,
      onInvertSelection: handleCompactExportInvertSelection,
      onRequestPreview: handleCompactExportPreviewRequest,
      onClosePreview: handleCompactExportPreviewClose,
      onBuildPreview: handleCompactInlineBuildPreview,
      onCopyExport: handleCompactInlineCopyExport,
      onDownloadExport: handleCompactInlineDownloadExport,
    },
  };
}

export type CompactHistory = ReturnType<typeof useCompactHistory>;
