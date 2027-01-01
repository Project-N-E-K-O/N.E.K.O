import { ClearChatScreenButton, useChatScreenVisibility } from './ChatScreenVisibility';
import clsx from 'clsx';
import {
  Component,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type MutableRefObject,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
  type RefObject,
  type WheelEvent as ReactWheelEvent,
} from 'react';
import { i18n } from '../i18n';
import MessageBlockView from './MessageBlockView';
import MessageReactions from './MessageReactions';
import { NekoIcon } from '../ui/NekoIcon';
import ScreenObservationExposure, { getScreenObservationAnchorIds } from './ScreenObservationExposure';
import ThinkingDots from './ThinkingDots';
import { isTopicHintMessage } from './TopicHintBubble';
import { hasVisibleMessageContent, isStickerOnlyMessage, type ChatMessage, type MessageAction } from '../message-schema';

export const COMPACT_EXPORT_SELECTION_LIMIT = 100;

const COMPACT_EXPORT_BOTTOM_THRESHOLD = 30;
const COMPACT_HISTORY_SCROLL_SETTLE_FRAMES = 36;
export const COMPACT_HISTORY_ROUTED_WHEEL_EVENT = 'neko:compact-history-routed-wheel';
export const COMPACT_HISTORY_SCROLLBAR_VISIBLE_MS = 860;
const COMPACT_HISTORY_SCROLLBAR_THUMB_MIN_HEIGHT = 24;
export const COMPACT_HISTORY_ENTER_DELAY_STEP_MS = 42;
export const COMPACT_HISTORY_ENTER_DELAY_MAX_MS = 420;
export const COMPACT_HISTORY_EXIT_DELAY_STEP_MS = 30;
export const COMPACT_HISTORY_EXIT_DELAY_MAX_MS = 320;

export function computeCompactHistoryEnterDelay(index: number, totalMessages: number): string {
  return `${Math.min(
    Math.max(totalMessages - 1 - index, 0) * COMPACT_HISTORY_ENTER_DELAY_STEP_MS,
    COMPACT_HISTORY_ENTER_DELAY_MAX_MS,
  )}ms`;
}

export function computeCompactHistoryExitDelay(index: number): string {
  return `${Math.min(index * COMPACT_HISTORY_EXIT_DELAY_STEP_MS, COMPACT_HISTORY_EXIT_DELAY_MAX_MS)}ms`;
}

export type CompactExportFormat = 'image' | 'markdown';
export type CompactExportImageStyle = 'neko' | 'original' | 'poster' | 'lyrics';
export type CompactExportImageFormat = 'png' | 'jpeg' | 'webp';

export type CompactExportActionRequest = {
  messageIds: string[];
  format: CompactExportFormat;
  imageStyle: CompactExportImageStyle;
  imageFormat: CompactExportImageFormat;
};

export type CompactExportPreviewResult =
  | { previewKind: 'empty' }
  | { previewKind: 'document'; previewDocument: string }
  | { previewKind: 'image'; previewUrl: string };

type CompactExportPreviewState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'ready'; result: CompactExportPreviewResult }
  | { status: 'failed'; message: string };

type ExportHistoryPanelProps = {
  practice?: boolean;
  messages: ChatMessage[];
  mode?: 'chat' | 'theater';
  theaterTitle?: string;
  theaterEnded?: boolean;
  theaterError?: string;
  onTheaterEnd?: () => void;
  selectedIds: Set<string>;
  selectedCount: number;
  selectableCount: number;
  autoScrollToBottom: boolean;
  scrollToBottomRequestId?: number;
  previewOpen: boolean;
  controlsOpen: boolean;
  choiceLayerAbove: boolean;
  visibilityState?: 'open' | 'closing';
  thinking?: boolean;
  thinkingLabel?: string;
  failedStatusLabel: string;
  onAutoScrollToBottomChange: (enabled: boolean) => void;
  onToggleMessage: (messageId: string) => void;
  onSelectAll: () => void;
  onClearSelection: () => void;
  onInvertSelection: () => void;
  onRequestPreview: () => void;
  onClosePreview: () => void;
  onBuildPreview: (request: CompactExportActionRequest) => Promise<CompactExportPreviewResult> | CompactExportPreviewResult;
  onCopyExport: (request: CompactExportActionRequest) => Promise<void> | void;
  onDownloadExport: (request: CompactExportActionRequest) => Promise<void> | void;
  onAction?: (message: ChatMessage, action: MessageAction) => void;
  historyResizeActive?: boolean;
  historyResizeContentLocked?: boolean;
  onHistoryResizePointerDown?: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onHistoryResizePointerMove?: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onHistoryResizePointerUp?: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onHistoryResizePointerCancel?: (event: ReactPointerEvent<HTMLDivElement>) => void;
};

type ScrollbarDragState = {
  pointerId: number;
  startY: number;
  startScrollTop: number;
  scrollableHeight: number;
  draggableTrackHeight: number;
};

type CompactHistoryScrollbarThumbState = {
  top: number;
  height: number;
  scrollable: boolean;
};

type CompactHistoryBubbleTone = {
  group: 'first' | 'same' | 'switch';
  complexity: 'plain' | 'rich';
  style: CSSProperties & Record<string, string>;
};

export function isCompactExportMessageSelectable(message: ChatMessage) {
  // Frontend-only topic-hint teasers are hidden from the history view and never
  // exported, so they must not count toward selectable/selected totals either —
  // otherwise the header count diverges from what's visible/selectable.
  return !!message.id && message.status !== 'sending' && !isTopicHintMessage(message)
    && hasVisibleMessageContent(message);
}

function isSelectionIgnoredTarget(target: EventTarget | null, currentTarget: EventTarget) {
  if (!(target instanceof Element) || !(currentTarget instanceof Element)) return false;
  const interactive = target.closest(
    'a, button, input, textarea, select, [data-compact-history-ignore-selection="true"], .message-block-image',
  );
  return !!interactive && interactive !== currentTarget;
}

function clampCompactHistoryValue(value: number, min: number, max: number) {
  return Math.min(Math.max(value, min), max);
}

function getCompactHistoryScrollbarMetrics(scrollNode: HTMLDivElement) {
  const scrollableHeight = scrollNode.scrollHeight - scrollNode.clientHeight;
  const trackHeight = scrollNode.clientHeight;
  if (scrollableHeight <= 0 || trackHeight <= 0 || scrollNode.scrollHeight <= 0) return null;
  const proportionalThumbHeight = (scrollNode.clientHeight / scrollNode.scrollHeight) * trackHeight;
  const thumbHeight = clampCompactHistoryValue(
    proportionalThumbHeight,
    Math.min(COMPACT_HISTORY_SCROLLBAR_THUMB_MIN_HEIGHT, trackHeight),
    trackHeight,
  );
  const draggableTrackHeight = trackHeight - thumbHeight;
  if (draggableTrackHeight <= 0) return null;
  return {
    scrollableHeight,
    trackHeight,
    thumbHeight,
    draggableTrackHeight,
  };
}

function getCompactHistoryMessageClassName(message: ChatMessage, selected: boolean, selectable: boolean, hasSelection: boolean) {
  const stickerOnly = isStickerOnlyMessage(message);
  return clsx('compact-export-history-message', {
    'is-user': message.role === 'user',
    'is-assistant': message.role === 'assistant' || message.role === 'tool',
    'is-visit-peer': message.role === 'tool',
    'is-system': message.role === 'system',
    'is-selected': selected,
    'is-unselected': hasSelection && selectable && !selected,
    'is-disabled': !selectable,
    'is-streaming': message.status === 'streaming',
    'is-failed': message.status === 'failed',
    'is-sticker-only': stickerOnly,
    'is-sticker-multi': stickerOnly && message.blocks.length > 1,
  });
}

function getCompactHistoryRoleGroup(message?: ChatMessage) {
  if (!message) return 'none';
  if (message.role === 'user') return 'user';
  if (message.role === 'tool') return 'visit-peer';
  if (message.role === 'assistant') return 'assistant';
  return 'system';
}

// Whose picture sits by the bubble. Theater lines and system notices have nobody to show.
function hasCompactHistoryAvatar(message: ChatMessage, mode: 'chat' | 'theater') {
  return mode === 'chat' && message.role !== 'system';
}

// One picture per run of lines from the same speaker, by the tail of the last bubble. During a visit the
// user's own lines name whom they speak to, so their author changes while the speaker does not.
function endsCompactHistorySpeakerRun(message: ChatMessage, nextMessage?: ChatMessage) {
  if (nextMessage?.role !== message.role) return true;
  return message.role !== 'user' && nextMessage.author !== message.author;
}

function CompactHistoryAvatar({ message }: { message: ChatMessage }) {
  const label = message.avatarLabel || message.author.trim().slice(0, 1).toUpperCase() || '?';
  return (
    // It sits outside the bubble's box, so screen captures have to mask it on its own.
    <span className="compact-export-history-avatar" data-neko-capture-mask="history" aria-hidden="true">
      {message.avatarUrl ? <img src={message.avatarUrl} alt="" draggable={false} /> : label}
    </span>
  );
}

function getStableCompactHistoryHash(seed: string) {
  let hash = 0;
  for (let index = 0; index < seed.length; index += 1) {
    hash = ((hash << 5) - hash + seed.charCodeAt(index)) | 0;
  }
  return Math.abs(hash);
}

function hasRichCompactHistoryContent(message: ChatMessage) {
  return message.blocks.some(
    block => block.type === 'image' || block.type === 'video' || block.type === 'sticker'
      || block.type === 'buttons' || block.type === 'html_card' || block.type === 'task_outcome',
  );
}

function getCompactHistoryBubbleTone(
  message: ChatMessage,
  index: number,
  previousMessage?: ChatMessage,
): CompactHistoryBubbleTone {
  const roleGroup = getCompactHistoryRoleGroup(message);
  const previousRoleGroup = getCompactHistoryRoleGroup(previousMessage);
  const group: CompactHistoryBubbleTone['group'] = index === 0
    ? 'first'
    : previousRoleGroup === roleGroup
      ? 'same'
      : 'switch';
  const richContent = hasRichCompactHistoryContent(message);
  const seed = message.id || `${message.role}:${message.createdAt ?? message.time}:${index}`;
  const hash = getStableCompactHistoryHash(seed);
  const sameGroupGaps = ['4px', '7px', '10px'];
  const switchGroupGaps = ['15px', '19px', '23px'];
  const gapSteps = group === 'same' ? sameGroupGaps : group === 'switch' ? switchGroupGaps : ['0px'];

  return {
    group,
    complexity: richContent ? 'rich' : 'plain',
    style: {
      // 去掉随机宽度 / 水平偏移 / 旋转（强迫症友好）：气泡规整、宽度统一（比历史区窄约 48px）、不歪扭。
      // 仅保留按分组的垂直间距（gap-before）——那是消息分组节奏，不是歪扭。
      '--compact-history-bubble-max-ratio': 'calc(100% - 48px)',
      '--compact-history-stagger-x': '0px',
      '--compact-history-gap-before': gapSteps[Math.floor(hash / 31) % gapSteps.length],
      '--compact-history-rotate': '0deg',
    },
  };
}

type HistoryViewport = { top: number; bottom: number };

function readViewportNearBottom(node: HTMLDivElement): HistoryViewport | null {
  const top = node.scrollTop;
  const bottom = node.scrollHeight - node.clientHeight;
  return bottom - top <= COMPACT_EXPORT_BOTTOM_THRESHOLD ? { top, bottom } : null;
}

type HistoryContentProps = {
  messages: ChatMessage[];
  thinking: boolean;
  scrollRef: RefObject<HTMLDivElement>;
  contentRef: RefObject<HTMLDivElement>;
  pinnedViewportRef: MutableRefObject<HistoryViewport | null>;
  children: ReactNode;
};

// 工具栏动画中，消息可能在 ResizeObserver 和 scroll 之前到达。只有在 React 写入消息
// 之前测量，才能确认视口已经收紧到旧内容的底边，而不是用户恰好上翻到同一个位置。
class HistoryContent extends Component<HistoryContentProps> {
  getSnapshotBeforeUpdate(previous: HistoryContentProps) {
    const { messages, thinking, scrollRef, pinnedViewportRef } = this.props;
    if (messages === previous.messages && thinking === previous.thinking) return null;
    if (!pinnedViewportRef.current || !scrollRef.current) return null;
    return readViewportNearBottom(scrollRef.current);
  }

  componentDidUpdate(_previous: HistoryContentProps, _state: unknown, snapshot: HistoryViewport | null) {
    if (snapshot) this.props.pinnedViewportRef.current = snapshot;
  }

  render() {
    return (
      <div ref={this.props.contentRef} className="compact-export-history-scroll-content">
        {this.props.children}
      </div>
    );
  }
}

export default function ExportHistoryPanel({
  practice = false,
  messages: allMessages,
  mode = 'chat',
  theaterTitle = '',
  theaterEnded = false,
  theaterError = '',
  onTheaterEnd,
  selectedIds,
  selectedCount,
  selectableCount,
  autoScrollToBottom,
  scrollToBottomRequestId,
  previewOpen,
  controlsOpen,
  choiceLayerAbove,
  visibilityState = 'open',
  thinking = false,
  thinkingLabel,
  failedStatusLabel,
  onAutoScrollToBottomChange,
  onToggleMessage,
  onSelectAll,
  onClearSelection,
  onInvertSelection,
  onRequestPreview,
  onClosePreview,
  onBuildPreview,
  onCopyExport,
  onDownloadExport,
  onAction,
  historyResizeActive,
  historyResizeContentLocked,
  onHistoryResizePointerDown,
  onHistoryResizePointerMove,
  onHistoryResizePointerUp,
  onHistoryResizePointerCancel,
}: ExportHistoryPanelProps) {
  // Frontend-only topic-hint teasers live in the host message list so they can
  // render, but they carry no real history — exclude them from the history view,
  // selection, and export so they can't show up as blank rows / empty entries.
  const messages = useMemo(
    () => allMessages.filter((message) => !isTopicHintMessage(message) && hasVisibleMessageContent(message)),
    [allMessages],
  );
  const { isMessageHidden } = useChatScreenVisibility();
  const displayMessages = useMemo(
    () => practice || mode === 'theater' ? messages : messages.filter(message => !isMessageHidden(message)),
    [messages, mode, practice, isMessageHidden],
  );
  const exposureAnchorIds = useMemo(
    () => getScreenObservationAnchorIds(messages, allMessages),
    [messages, allMessages],
  );
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const scrollContentRef = useRef<HTMLDivElement | null>(null);
  const autoScrollToBottomRef = useRef(autoScrollToBottom);
  const pinnedViewportRef = useRef<HistoryViewport | null>(null);
  const scrollbarDragRef = useRef<ScrollbarDragState | null>(null);
  const desktopHistoryHoverActiveRef = useRef(false);
  const scrollbarVisibleTimerRef = useRef<number | null>(null);
  const previewObjectUrlRef = useRef<string | null>(null);
  const enterDelayByMessageIdRef = useRef<Map<string, string>>(new Map());
  const previousVisibilityStateRef = useRef<'open' | 'closing' | null>(null);
  const routedWheelHandlerRef = useRef<() => void>(() => {});
  // 记录上一次几何刷新时的可视窗口高度，用于判断 resize 方向（缩小 vs 增高）。
  const lastGeometryClientHeightRef = useRef<number | null>(null);
  const [exportFormat, setExportFormat] = useState<CompactExportFormat>('image');
  const [imageStyle, setImageStyle] = useState<CompactExportImageStyle>('neko');
  const [imageFormat, setImageFormat] = useState<CompactExportImageFormat>('png');
  const [pendingAction, setPendingAction] = useState<'copy' | 'download' | null>(null);
  const [exportActionError, setExportActionError] = useState<string | null>(null);
  const [previewState, setPreviewState] = useState<CompactExportPreviewState>({ status: 'idle' });
  const [scrollbarVisible, setScrollbarVisible] = useState(false);
  const [scrollbarThumbState, setScrollbarThumbState] = useState<CompactHistoryScrollbarThumbState>({
    top: 0,
    height: 0,
    scrollable: false,
  });
  const selectedMessages = displayMessages.filter(message => selectedIds.has(message.id));
  const previewHasSelection = selectedMessages.length > 0;
  const selectedMessageIds = selectedMessages.map(message => message.id);
  const selectedMessageSignature = selectedMessages.map(message => [
    message.id,
    message.role,
    message.author,
    message.time,
    message.status || '',
    JSON.stringify(message.blocks),
    JSON.stringify(message.reaction),
  ].join('')).join('');
  const exportBusy = pendingAction !== null;
  const exportActionsDisabled = !previewHasSelection || exportBusy;
  const historyInteractive = visibilityState === 'open';
  const selectionControlsInteractive = mode === 'chat' && historyInteractive && controlsOpen;
  const historyHasContent = displayMessages.length > 0 || thinking;
  const scrollbarHitVisible = scrollbarVisible
    && !!scrollRef.current
    && !!getCompactHistoryScrollbarMetrics(scrollRef.current);
  const openingEnterDelayByMessageId = useMemo(() => (
    visibilityState === 'open' && previousVisibilityStateRef.current !== 'open'
      ? new Map(messages.map((message, index) => [
        message.id,
        computeCompactHistoryEnterDelay(index, messages.length),
      ]))
      : null
  ), [messages, visibilityState]);

  useLayoutEffect(() => {
    if (openingEnterDelayByMessageId) {
      enterDelayByMessageIdRef.current = openingEnterDelayByMessageId;
    }
    previousVisibilityStateRef.current = visibilityState;
  }, [openingEnterDelayByMessageId, visibilityState]);

  function resolveCompactHistoryEnterDelay(message: ChatMessage, index: number): string {
    const existingDelay = openingEnterDelayByMessageId?.get(message.id)
      ?? enterDelayByMessageIdRef.current.get(message.id);
    if (existingDelay !== undefined) return existingDelay;
    return visibilityState === 'open'
      ? '0ms'
      : computeCompactHistoryEnterDelay(index, messages.length);
  }

  function clearScrollbarVisibleTimer() {
    if (scrollbarVisibleTimerRef.current === null) return;
    window.clearTimeout(scrollbarVisibleTimerRef.current);
    scrollbarVisibleTimerRef.current = null;
  }

  function updateScrollbarThumbState() {
    const scrollNode = scrollRef.current;
    const metrics = scrollNode ? getCompactHistoryScrollbarMetrics(scrollNode) : null;
    if (!scrollNode || !metrics) {
      setScrollbarThumbState(prev => (
        prev.scrollable ? { top: 0, height: 0, scrollable: false } : prev
      ));
      return;
    }
    const top = Math.round(metrics.draggableTrackHeight * (scrollNode.scrollTop / metrics.scrollableHeight));
    const height = Math.round(metrics.thumbHeight);
    setScrollbarThumbState(prev => {
      if (prev.scrollable && prev.top === top && prev.height === height) return prev;
      return { top, height, scrollable: true };
    });
  }

  function revealScrollbarForWheel() {
    if (!historyInteractive) return;
    clearScrollbarVisibleTimer();
    updateScrollbarThumbState();
    setScrollbarVisible(true);
    if (desktopHistoryHoverActiveRef.current) return;
    scrollbarVisibleTimerRef.current = window.setTimeout(() => {
      scrollbarVisibleTimerRef.current = null;
      setScrollbarVisible(false);
    }, COMPACT_HISTORY_SCROLLBAR_VISIBLE_MS);
  }

  function handleWheel(event: ReactWheelEvent<HTMLDivElement>) {
    event.stopPropagation();
    if (event.deltaX !== 0 || event.deltaY !== 0 || event.deltaZ !== 0) {
      revealScrollbarForWheel();
    }
  }

  function handleScrollbarWheel(event: ReactWheelEvent<HTMLDivElement>) {
    if (!historyInteractive) return;
    const scrollNode = scrollRef.current;
    if (!scrollNode) return;
    const delta = event.deltaY !== 0 ? event.deltaY : event.deltaX;
    if (delta === 0) return;
    event.preventDefault();
    event.stopPropagation();
    scrollNode.scrollTop += delta;
    handleScroll();
    revealScrollbarForWheel();
  }

  function handleScrollbarPointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    if (!historyInteractive || !scrollbarVisible) return;
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    const scrollNode = scrollRef.current;
    if (!scrollNode) return;
    const metrics = getCompactHistoryScrollbarMetrics(scrollNode);
    if (!metrics) return;
    const rect = scrollNode.getBoundingClientRect();
    const localY = event.clientY - rect.top;
    const thumbTop = metrics.draggableTrackHeight * (scrollNode.scrollTop / metrics.scrollableHeight);
    const thumbBottom = thumbTop + metrics.thumbHeight;
    event.preventDefault();
    event.stopPropagation();
    clearScrollbarVisibleTimer();
    setScrollbarVisible(true);
    if (localY < thumbTop || localY > thumbBottom) {
      scrollNode.scrollTop = clampCompactHistoryValue(
        ((localY - metrics.thumbHeight / 2) / metrics.draggableTrackHeight) * metrics.scrollableHeight,
        0,
        metrics.scrollableHeight,
      );
      handleScroll();
    }
    scrollbarDragRef.current = {
      pointerId: event.pointerId,
      startY: event.clientY,
      startScrollTop: scrollNode.scrollTop,
      scrollableHeight: metrics.scrollableHeight,
      draggableTrackHeight: metrics.draggableTrackHeight,
    };
    event.currentTarget.setPointerCapture?.(event.pointerId);
  }

  function handleScrollbarPointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = scrollbarDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const scrollNode = scrollRef.current;
    if (!scrollNode) return;
    event.preventDefault();
    event.stopPropagation();
    const deltaY = event.clientY - drag.startY;
    scrollNode.scrollTop = clampCompactHistoryValue(
      drag.startScrollTop + (deltaY / drag.draggableTrackHeight) * drag.scrollableHeight,
      0,
      drag.scrollableHeight,
    );
    handleScroll();
  }

  function finishScrollbarPointerDrag(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = scrollbarDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    scrollbarDragRef.current = null;
    event.stopPropagation();
    try {
      if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
        event.currentTarget.releasePointerCapture?.(event.pointerId);
      }
    } catch (_) {
      // Some hosts release capture before dispatching the final capture event.
    }
    revealScrollbarForWheel();
  }

  useEffect(() => {
    if (historyInteractive) return;
    clearScrollbarVisibleTimer();
    setScrollbarVisible(false);
    setScrollbarThumbState(prev => (
      prev.scrollable ? { top: 0, height: 0, scrollable: false } : prev
    ));
    scrollbarDragRef.current = null;
    desktopHistoryHoverActiveRef.current = false;
  }, [historyInteractive]);

  useEffect(() => {
    function handleDesktopHistoryHoverStateChange(event: Event) {
      if (!historyInteractive) return;
      const detail = (event as CustomEvent<{ active?: boolean }>).detail;
      desktopHistoryHoverActiveRef.current = detail?.active === true;
      clearScrollbarVisibleTimer();
      if (desktopHistoryHoverActiveRef.current) {
        updateScrollbarThumbState();
      }
      setScrollbarVisible(desktopHistoryHoverActiveRef.current);
    }

    window.addEventListener('neko:compact-history-hover-state-change', handleDesktopHistoryHoverStateChange);
    return () => {
      window.removeEventListener('neko:compact-history-hover-state-change', handleDesktopHistoryHoverStateChange);
    };
  }, [historyInteractive]);

  function revokeCompactPreviewObjectUrl() {
    if (!previewObjectUrlRef.current) return;
    URL.revokeObjectURL(previewObjectUrlRef.current);
    previewObjectUrlRef.current = null;
  }

  useLayoutEffect(() => {
    autoScrollToBottomRef.current = autoScrollToBottom;
    // 切换预览会替换容器，打开历史或主动发送则要回到底部，都不能沿用之前的滚动位置。
    pinnedViewportRef.current = null;
  }, [autoScrollToBottom, previewOpen, scrollToBottomRequestId]);

  function rememberPinnedViewport(node: HTMLDivElement) {
    const top = node.scrollTop;
    pinnedViewportRef.current = { top, bottom: top };
  }

  function observeHistoryBottom(node: HTMLDivElement) {
    if (!autoScrollToBottomRef.current) return;
    const viewport = readViewportNearBottom(node);
    if (viewport) pinnedViewportRef.current = viewport;
  }

  function pinHistoryBottom(node: HTMLDivElement, bottom = node.scrollHeight) {
    // 上翻已经移动了视口，但 scroll 事件可能晚于图片加载。内容缩短时浏览器也会
    // 减小 scrollTop，此时仍在新底边，继续跟随。
    const previous = pinnedViewportRef.current;
    const top = node.scrollTop;
    if (previous && top < previous.top && previous.bottom - top > COMPACT_EXPORT_BOTTOM_THRESHOLD
      && node.scrollHeight - node.clientHeight - top > COMPACT_EXPORT_BOTTOM_THRESHOLD) return;
    node.scrollTop = bottom;
    rememberPinnedViewport(node);
  }

  useLayoutEffect(() => {
    if (!autoScrollToBottom) return;
    const scrollNode = scrollRef.current;
    if (!scrollNode) return;
    let frameId: number | null = null;
    let remainingFrames = COMPACT_HISTORY_SCROLL_SETTLE_FRAMES;
    const pinScrollToBottom = () => {
      if (!autoScrollToBottomRef.current) return;
      pinHistoryBottom(scrollNode);
      remainingFrames -= 1;
      if (remainingFrames <= 0) {
        frameId = null;
        return;
      }
      frameId = window.requestAnimationFrame(pinScrollToBottom);
    };
    pinScrollToBottom();
    return () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
    };
  }, [autoScrollToBottom, displayMessages, previewOpen, visibilityState, thinking, scrollToBottomRequestId]);

  // 图片（尤其是远端表情包 / GIF）可能在上面的固定 settle 帧结束后才完成解码。若图片块没有
  // width/height 元数据，它会从 0 高度增长到固有高度；此时 scrollHeight 增大但 scrollTop 不会
  // 自动跟随，最新消息就只剩顶部一截露在输入框上方。监听真实内容尺寸，并用 capture load 兜底
  // Chromium 未报告尺寸变化的缓存图片；只在用户仍处于自动跟随状态时钉底，避免打断查看旧消息。
  useLayoutEffect(() => {
    if (previewOpen) return undefined;
    const scrollNode = scrollRef.current;
    const contentNode = scrollContentRef.current;
    if (!scrollNode || !contentNode) return undefined;

    let frameId: number | null = null;
    const handleContentResize = () => {
      // 拉窄聊天条会让多条消息同时换行。绘制前就要跟到新底边，只有宿主的点击区域可以等下一帧。
      if (autoScrollToBottomRef.current) {
        const bottom = scrollNode.scrollHeight - scrollNode.clientHeight;
        if (bottom - scrollNode.scrollTop > 1) {
          pinHistoryBottom(scrollNode, bottom);
        } else {
          // 变宽时浏览器会自动把 scrollTop 限制在新底边。记下它，避免迟到的 scroll 被当成上翻。
          rememberPinnedViewport(scrollNode);
        }
      }
      if (frameId !== null) return;
      frameId = window.requestAnimationFrame(() => {
        frameId = null;
        window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
      });
    };
    const handleCapturedAssetLoad = (event: Event) => {
      if (event.target instanceof HTMLImageElement) {
        handleContentResize();
      }
    };

    scrollNode.addEventListener('load', handleCapturedAssetLoad, true);
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(entries => {
        // 工具栏的 CSS 过渡只改变视口时，不强写 scrollTop。
        if (entries.some(entry => entry.target === contentNode)) handleContentResize();
        else observeHistoryBottom(scrollNode);
      });
      observer.observe(contentNode);
      observer.observe(scrollNode);
    }

    return () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      scrollNode.removeEventListener('load', handleCapturedAssetLoad, true);
      observer?.disconnect();
    };
  }, [historyHasContent, previewOpen]);

  // 拖动开始/结束两个边界：content 的布局高度在 resizing 切换瞬间从 100% ↔ max 跳变（见 styles.css），
  // 若用户停在底部需同步把可视窗口重新锚定到下端，否则开始拖时内容会因 content 突然撑高而相对上移、
  // 结束时又下落，产生跳动。useLayoutEffect 在 data 属性应用、布局更新后、绘制前同步钉底，无闪烁。
  // 同时把方向判断的基线（lastGeometryClientHeight）重置为当前值，让边界后第一帧 refresh 与正确基线比较。
  useLayoutEffect(() => {
    const scrollNode = scrollRef.current;
    if (!scrollNode) return;
    lastGeometryClientHeightRef.current = scrollNode.clientHeight;
    if (!historyResizeContentLocked) return;
    if (!autoScrollToBottomRef.current) return;
    pinHistoryBottom(scrollNode, scrollNode.scrollHeight - scrollNode.clientHeight);
  }, [historyResizeContentLocked]);

  // slot / max 高度变化（拖 resize bar、视口/工作区/宽度变化触发的 reapply）只裁剪 scroll 盒可视窗口，
  // 内容不再 reflow。仅当用户当前停在底部（autoScrollToBottom）时处理，否则尊重其向上查看老消息的位置。
  //
  // 方向化钉底：只在「缩小」（可视窗口高度变小）时强制把可视窗口重新锚定到下端——此时若不钉底，下端会随
  // 窗口收缩移出视野（实测：clientHeight 减、scrollTop 不动 → 最下气泡逐帧上移出界）。而「增高」方向
  // 下端本就在视野里，浏览器会把 scrollTop 自然 clamp 到新的 (scrollHeight - clientHeight)、底部保持锚定，
  // 无需手动写 scrollTop；继续每帧强写会与「正被增高揭出的上方新气泡的重排」打架，产生跳变抖动（问题 2 根因）。
  // 故增高/不变时跳过强制钉底，交给浏览器自然 clamp —— 卷帘从上往下收照旧，且消除展开抖动。
  useEffect(() => {
    function handleGeometryRefresh() {
      const scrollNode = scrollRef.current;
      if (!scrollNode) return;
      // 同步读 clientHeight（事件在 CSS 变量写入后同步派发，已是新值）判断方向。
      const nextClientHeight = scrollNode.clientHeight;
      const previousClientHeight = lastGeometryClientHeightRef.current;
      lastGeometryClientHeightRef.current = nextClientHeight;
      if (!autoScrollToBottomRef.current) return;
      if (previousClientHeight === null || nextClientHeight >= previousClientHeight) {
        observeHistoryBottom(scrollNode);
        return;
      }
      // 缩小：同步钉底，把下端重新锚回可视窗口底部。
      pinHistoryBottom(scrollNode, scrollNode.scrollHeight - nextClientHeight);
    }
    // 宿主写入新宽度后立即记下浏览器收紧的底边。图片可能在 scroll 和 ResizeObserver
    // 之前就补回内容高度，届时已经读不到变宽后短暂出现的底部位置。
    window.addEventListener('neko:compact-surface-layout-change', handleGeometryRefresh);
    window.addEventListener('neko:compact-interaction-geometry-refresh', handleGeometryRefresh);
    return () => {
      window.removeEventListener('neko:compact-surface-layout-change', handleGeometryRefresh);
      window.removeEventListener('neko:compact-interaction-geometry-refresh', handleGeometryRefresh);
    };
  }, []);

  useEffect(() => {
    if (practice || !previewOpen) {
      revokeCompactPreviewObjectUrl();
      setExportActionError(null);
      setPreviewState({ status: 'idle' });
      return;
    }
    if (!previewHasSelection) {
      revokeCompactPreviewObjectUrl();
      setPreviewState({ status: 'ready', result: { previewKind: 'empty' } });
      return;
    }

    let cancelled = false;
    const request: CompactExportActionRequest = {
      messageIds: selectedMessageIds,
      format: exportFormat,
      imageStyle,
      imageFormat,
    };
    revokeCompactPreviewObjectUrl();
    setPreviewState({ status: 'loading' });
    Promise.resolve()
      .then(() => onBuildPreview(request))
      .then((result) => {
        if (cancelled) {
          if (result.previewKind === 'image') {
            URL.revokeObjectURL(result.previewUrl);
          }
          return;
        }
        if (result.previewKind === 'image') {
          previewObjectUrlRef.current = result.previewUrl;
        }
        setPreviewState({ status: 'ready', result });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        const message = error instanceof Error ? error.message : String(error);
        setPreviewState({ status: 'failed', message });
      });

    return () => {
      cancelled = true;
    };
  }, [practice, previewOpen, previewHasSelection, selectedMessageSignature, exportFormat, imageStyle, imageFormat, onBuildPreview]);

  useEffect(() => () => {
    revokeCompactPreviewObjectUrl();
  }, []);

  useEffect(() => () => {
    clearScrollbarVisibleTimer();
  }, []);

  function handleScroll() {
    const scrollNode = scrollRef.current;
    if (!scrollNode) return;
    // 钉底触发的 scroll 可能在下一次换行后才送达，此时离新底边变远不代表用户上翻。
    const pinned = pinnedViewportRef.current?.top === scrollNode.scrollTop;
    const viewport = readViewportNearBottom(scrollNode);
    // 同帧的尺寸监听和已排队的钉底可能早于父组件提交，先让它们看到本次滚动的结果。
    const follow = viewport !== null || (pinned && autoScrollToBottomRef.current);
    // 迟到的 scroll 不能把尚未到达的新底边记为累计上翻的起点。
    if (viewport || !follow) pinnedViewportRef.current = viewport;
    autoScrollToBottomRef.current = follow;
    onAutoScrollToBottomChange(follow);
    updateScrollbarThumbState();
  }

  routedWheelHandlerRef.current = () => {
    if (!historyInteractive) return;
    handleScroll();
    revealScrollbarForWheel();
  };

  useEffect(() => {
    const scrollNode = scrollRef.current;
    if (!scrollNode) return undefined;
    const handleRoutedWheel = () => routedWheelHandlerRef.current();
    scrollNode.addEventListener(COMPACT_HISTORY_ROUTED_WHEEL_EVENT, handleRoutedWheel);
    return () => {
      scrollNode.removeEventListener(COMPACT_HISTORY_ROUTED_WHEEL_EVENT, handleRoutedWheel);
    };
  }, [historyInteractive, previewOpen, visibilityState]);

  function handleClick(event: ReactMouseEvent<HTMLElement>, message: ChatMessage, selectable: boolean) {
    if (!selectable) return;
    if (isSelectionIgnoredTarget(event.target, event.currentTarget)) return;
    if (!selectionControlsInteractive) return;
    // 气泡是 user-select:text，可划词复制；拖选文字后 mouseup 也会再冒出一次 click。
    // 此刻若存在非折叠的非空选区，说明用户在复制文本而非勾选，跳过 toggle 避免误选。
    const selection = typeof window !== 'undefined' ? window.getSelection() : null;
    if (selection && !selection.isCollapsed && selection.toString().trim().length > 0) return;
    onToggleMessage(message.id);
  }

  function handleKeyDown(event: ReactKeyboardEvent<HTMLElement>, message: ChatMessage, selectable: boolean) {
    if (!selectable) return;
    if (isSelectionIgnoredTarget(event.target, event.currentTarget)) return;
    if (!selectionControlsInteractive) return;
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    onToggleMessage(message.id);
  }

  function buildExportActionRequest(): CompactExportActionRequest {
    return {
      messageIds: selectedMessageIds,
      format: exportFormat,
      imageStyle,
      imageFormat,
    };
  }

  async function runExportAction(kind: 'copy' | 'download') {
    if (exportActionsDisabled) return;
    setPendingAction(kind);
    setExportActionError(null);
    try {
      const request = buildExportActionRequest();
      if (kind === 'copy') {
        await onCopyExport(request);
      } else {
        await onDownloadExport(request);
      }
    } catch (error) {
      console.error('[ExportHistoryPanel] export action failed', error);
      setExportActionError(i18n('chat.exportActionFailed', 'Export failed. Please try again.'));
    } finally {
      setPendingAction(null);
    }
  }

  const exportFormatOptions: { id: CompactExportFormat; label: string }[] = [
    { id: 'image', label: i18n('chat.exportFormatImage', 'Image') },
    { id: 'markdown', label: i18n('chat.exportFormatMarkdown', 'Markdown') },
  ];
  const imageStyleOptions: { id: CompactExportImageStyle; label: string }[] = [
    { id: 'neko', label: i18n('chat.exportImageStyleNeko', 'N.E.K.O') },
    { id: 'original', label: i18n('chat.exportImageStyleOriginal', 'Original') },
    { id: 'poster', label: i18n('chat.exportImageStylePoster', 'Fresh') },
    { id: 'lyrics', label: i18n('chat.exportImageStyleLyrics', 'Lyrics') },
  ];
  const imageFormatOptions: { id: CompactExportImageFormat; label: string }[] = [
    { id: 'png', label: i18n('chat.exportImageFormatPng', 'PNG') },
    { id: 'jpeg', label: i18n('chat.exportImageFormatJpeg', 'JPEG') },
    { id: 'webp', label: i18n('chat.exportImageFormatWebp', 'WebP') },
  ];

  function renderSelectedMessageFallback() {
    if (!previewHasSelection) return null;
    return (
      <div className="compact-export-preview-fallback" role="list" aria-label={i18n('chat.exportPreviewTitle', 'Export Preview')}>
        {selectedMessages.map((message) => {
          const streaming = message.status === 'streaming';
          const stickerOnly = isStickerOnlyMessage(message);
          return (
            <article
              key={message.id}
              className={clsx('compact-export-preview-message', {
                'is-user': message.role === 'user',
                'is-assistant': message.role === 'assistant' || message.role === 'tool',
                'is-visit-peer': message.role === 'tool',
                'is-system': message.role === 'system',
                'is-sticker-only': stickerOnly,
                'is-sticker-multi': stickerOnly && message.blocks.length > 1,
              })}
              role="listitem"
              data-compact-export-preview-message-id={message.id}
              data-message-role={message.role}
            >
              <div className="compact-export-preview-bubble">
                <div className="compact-export-preview-meta">
                  <span className="compact-export-preview-author">{message.author}</span>
                  <span className="compact-export-preview-time">{message.time}</span>
                </div>
                <div className="compact-export-preview-content">
                  {message.blocks.map((block, index) => (
                    <MessageBlockView
                      key={`${message.id}-preview-${block.type}-${index}`}
                      interactive={false}
                      presentation="bubble"
                      block={block}
                      message={message}
                      isStreaming={streaming}
                      onAction={onAction}
                    />
                  ))}
                </div>
              </div>
              <MessageReactions message={message} />
            </article>
          );
        })}
      </div>
    );
  }

  function renderPreviewStage() {
    if (practice) return renderSelectedMessageFallback();
    if (!previewHasSelection) {
      return (
        <div className="compact-export-preview-empty" role="status" aria-live="polite">
          {i18n('chat.exportSelectionEmpty', 'Select at least one message to export.')}
        </div>
      );
    }
    if (previewState.status === 'loading' || previewState.status === 'idle') {
      return (
        <div className="compact-export-preview-placeholder" role="status" aria-live="polite">
          {i18n('chat.exportPreviewLoading', 'Generating preview...')}
        </div>
      );
    }
    if (previewState.status === 'failed') {
      return (
        <div className="compact-export-preview-stage is-fallback">
          <div className="compact-export-preview-placeholder" role="status" aria-live="polite">
            {i18n('chat.exportPreviewFailed', 'Failed to build the preview.')}
          </div>
          {renderSelectedMessageFallback()}
        </div>
      );
    }
    if (previewState.result.previewKind === 'empty') {
      return (
        <div className="compact-export-preview-empty" role="status" aria-live="polite">
          {i18n('chat.exportSelectionEmpty', 'Select at least one message to export.')}
        </div>
      );
    }
    if (previewState.result.previewKind === 'image') {
      return (
        <div className="compact-export-preview-stage" data-compact-history-ignore-selection="true">
          <img
            className="compact-export-preview-image"
            src={previewState.result.previewUrl}
            alt={i18n('chat.exportPreviewTitle', 'Export Preview')}
          />
        </div>
      );
    }
    return (
      <div className="compact-export-preview-stage" data-compact-history-ignore-selection="true">
        <iframe
          className="compact-export-preview-frame"
          title={i18n('chat.exportPreviewTitle', 'Export Preview')}
          srcDoc={previewState.result.previewDocument}
          sandbox="allow-scripts"
        />
      </div>
    );
  }

  const previewNode = (
    <div
      className="compact-export-preview-region"
      data-compact-export-preview-open="true"
      data-neko-capture-mask="history"
      data-compact-hit-region="true"
      data-compact-hit-region-id="history:preview"
      data-compact-hit-region-kind="preview"
    >
      <div className="compact-export-preview-header">
        <button
          type="button"
          className="compact-export-preview-back"
          onClick={onClosePreview}
          aria-label={i18n('chat.previewClose', 'Close')}
          data-neko-tooltip={i18n('chat.previewClose', 'Close')}
        >
          <NekoIcon name="chev-left" className="compact-export-preview-back-icon" />
        </button>
        <div className="compact-export-preview-heading">
          <div className="compact-export-preview-title">{i18n('chat.exportPreviewTitle', 'Export Preview')}</div>
          <div className="compact-export-preview-subtitle" aria-live="polite">
            {selectedCount}/{selectableCount}
          </div>
        </div>
      </div>
      {/* 窗口矮时只有中间这一段自己滚，返回和导出一直露着 */}
      <div className="compact-export-preview-body">
        {exportFormatOptions.length > 1 ? (
          <div className="compact-export-preview-format-strip" aria-label={i18n('chat.exportFormatLabel', 'Export Format')}>
            {exportFormatOptions.map(option => (
              <button
                key={option.id}
                type="button"
                className={clsx('compact-export-preview-chip', {
                  'is-active': exportFormat === option.id,
                })}
                aria-pressed={exportFormat === option.id}
                onClick={() => setExportFormat(option.id)}
              >
                {option.label}
              </button>
            ))}
          </div>
        ) : null}
        {exportFormat === 'image' ? (
          <div className="compact-export-preview-options" aria-label={i18n('chat.exportFormatImage', 'Image')}>
            <div className="compact-export-preview-option-row">
              {imageStyleOptions.map(option => (
                <button
                  key={option.id}
                  type="button"
                  className={clsx('compact-export-preview-chip', {
                    'is-active': imageStyle === option.id,
                  })}
                  aria-pressed={imageStyle === option.id}
                  onClick={() => setImageStyle(option.id)}
                >
                  {option.label}
                </button>
              ))}
            </div>
            <div className="compact-export-preview-option-row">
              {imageFormatOptions.map(option => (
                <button
                  key={option.id}
                  type="button"
                  className={clsx('compact-export-preview-chip', {
                    'is-active': imageFormat === option.id,
                  })}
                  aria-pressed={imageFormat === option.id}
                  onClick={() => setImageFormat(option.id)}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
        ) : null}
        {renderPreviewStage()}
      </div>
      <div className="compact-export-preview-actions" role="group" aria-label={i18n('chat.exportAction', 'Export')}>
        <button
          type="button"
          className="compact-export-preview-action"
          disabled={practice || exportActionsDisabled}
          onClick={() => { void runExportAction('copy'); }}
        >
          {i18n('chat.copyToClipboard', 'Copy to Clipboard')}
        </button>
        <button
          type="button"
          className="compact-export-preview-action compact-export-preview-action-primary"
          disabled={practice || exportActionsDisabled}
          onClick={() => { void runExportAction('download'); }}
        >
          {i18n('chat.exportAction', 'Export')}
        </button>
      </div>
      {exportActionError ? (
        <div className="compact-export-preview-error" role="status" aria-live="polite">
          {exportActionError}
        </div>
      ) : null}
    </div>
  );

  return (
    <section
      {...(choiceLayerAbove ? { inert: '' } : {})}
      className={clsx('compact-export-history-anchor', {
        'under-choice-prompt': choiceLayerAbove,
        'has-preview': previewOpen,
        'controls-collapsed': !previewOpen && !controlsOpen,
        'is-theater-history': mode === 'theater',
      })}
      data-compact-geometry-owner="surface"
      data-compact-geometry-item="history"
      data-compact-geometry-hit-scope="children"
      data-compact-no-drag="true"
      data-compact-export-history-open={historyInteractive ? 'true' : 'false'}
      data-compact-export-history-visibility={visibilityState}
      data-compact-export-history-resizing={historyResizeActive ? 'true' : 'false'}
      data-compact-export-history-content-locked={historyResizeContentLocked ? 'true' : 'false'}
      data-compact-export-preview-open={previewOpen ? 'true' : 'false'}
      data-compact-export-under-choice={choiceLayerAbove ? 'true' : 'false'}
      aria-label={mode === 'theater'
        ? i18n('theater.performanceHistory', 'Theater performance history')
        : i18n('chat.exportConversation', 'Export Conversation')}
      onPointerDown={(event) => event.stopPropagation()}
      onPointerMove={(event) => event.stopPropagation()}
      onPointerUp={(event) => event.stopPropagation()}
      onClick={(event) => event.stopPropagation()}
    >
      <div className="compact-export-history-panel">
      {mode === 'theater' && !previewOpen ? (
        <div className="compact-theater-history-header">
          <div className="compact-theater-history-header-row">
            <span>{i18n('theater.inProgress', 'In theater')} · {theaterTitle}</span>
            {/* 历史面板只允许声明过的子元素接收鼠标事件；结束按钮必须单独登记，
                否则透明桌面窗口会把点击穿透到下层窗口。 */}
            <button
              type="button"
              data-compact-hit-region={historyInteractive ? 'true' : undefined}
              data-compact-hit-region-id={historyInteractive ? 'history:theater-end' : undefined}
              data-compact-hit-region-kind={historyInteractive ? 'theater-end' : undefined}
              data-compact-no-drag="true"
              disabled={!historyInteractive}
              onClick={() => {
                if (historyInteractive) onTheaterEnd?.();
              }}
            >
              {theaterEnded
                ? i18n('theater.returnToStories', 'Return to stories')
                : i18n('theater.endPerformance', 'End performance')}
            </button>
          </div>
          {theaterError ? <div className="compact-theater-history-error" role="alert">{theaterError}</div> : null}
        </div>
      ) : null}
      {previewOpen ? previewNode : (
        <>
          {/* 堆砌区顶部的高度 resize bar：平时透明，hover / 拖动中半透明显现（is-active）。
              放在 scroll 之前，命中区随 anchor 的 children hit-scope 上报给宿主、Electron 下可点不穿透。 */}
          {!practice && <div
            className={clsx('compact-export-history-resize-bar', { 'is-active': historyResizeActive })}
            data-compact-hit-region={historyInteractive && !choiceLayerAbove ? 'true' : undefined}
            data-compact-hit-region-id={historyInteractive && !choiceLayerAbove ? 'history:resize' : undefined}
            data-compact-hit-region-kind={historyInteractive && !choiceLayerAbove ? 'resize' : undefined}
            data-compact-no-drag="true"
            aria-hidden="true"
            onPointerDown={onHistoryResizePointerDown}
            onPointerMove={onHistoryResizePointerMove}
            onPointerUp={onHistoryResizePointerUp}
            onPointerCancel={onHistoryResizePointerCancel}
            onLostPointerCapture={onHistoryResizePointerCancel}
          />}
          <div
            ref={scrollRef}
            className="compact-export-history-scroll"
            role="list"
            aria-label={mode === 'theater'
              ? i18n('theater.performanceHistory', 'Theater performance history')
              : i18n('chat.messageListAriaLabel', 'Chat messages')}
            data-compact-hit-region={historyInteractive && !choiceLayerAbove ? 'true' : undefined}
            data-compact-hit-region-id={historyInteractive && !choiceLayerAbove ? 'history:scroll' : undefined}
            data-compact-hit-region-kind={historyInteractive && !choiceLayerAbove ? 'scroll' : undefined}
            data-compact-scrollbar-visible={scrollbarVisible ? 'true' : undefined}
            onScroll={handleScroll}
            onWheel={handleWheel}
            onTouchMove={(event) => event.stopPropagation()}
          >
            {historyHasContent ? (
              <HistoryContent
                messages={displayMessages}
                thinking={thinking}
                scrollRef={scrollRef}
                contentRef={scrollContentRef}
                pinnedViewportRef={pinnedViewportRef}
              >
                {displayMessages.map((message, index) => {
                  const selectable = isCompactExportMessageSelectable(message);
                  const selected = selectedIds.has(message.id);
                  const selectionEnabled = selectionControlsInteractive && selectable;
                  const failed = message.status === 'failed';
                  const streaming = message.status === 'streaming';
                  const tone = getCompactHistoryBubbleTone(message, index, displayMessages[index - 1]);
                  const hasAvatar = hasCompactHistoryAvatar(message, mode);
                  const motionStyle: CSSProperties & Record<string, string> = {
                    '--compact-history-enter-delay': resolveCompactHistoryEnterDelay(message, index),
                    '--compact-history-exit-delay': computeCompactHistoryExitDelay(index),
                  };
                  return (
                    <article
                      key={message.id}
                      className={clsx(
                        getCompactHistoryMessageClassName(message, selected, selectable, selectedCount > 0),
                        { 'has-avatar': hasAvatar },
                      )}
                      style={{
                        ...tone.style,
                        ...motionStyle,
                      }}
                      role="listitem"
                      data-compact-export-history-message-id={message.id}
                      data-compact-history-group={tone.group}
                      data-compact-history-complexity={tone.complexity}
                      data-message-role={message.role}
                      data-message-status={message.status || ''}
                    >
                      <div
                        className="compact-export-history-bubble"
                        data-neko-capture-mask="history"
                        role={selectionEnabled ? 'button' : undefined}
                        aria-pressed={selectionEnabled ? selected : undefined}
                        aria-disabled={selectionEnabled ? false : undefined}
                        tabIndex={selectionEnabled ? 0 : -1}
                        data-compact-hit-region={historyInteractive ? 'true' : undefined}
                        data-compact-hit-region-id={historyInteractive ? `history:message:${message.id}` : undefined}
                        data-compact-hit-region-kind={historyInteractive ? 'message' : undefined}
                        onClick={(event) => handleClick(event, message, selectable)}
                        onKeyDown={(event) => handleKeyDown(event, message, selectable)}
                      >
                        {hasAvatar && endsCompactHistorySpeakerRun(message, displayMessages[index + 1])
                          ? <CompactHistoryAvatar message={message} />
                          : null}
                        <span className="compact-export-history-check" aria-hidden="true" />
                        <div className="compact-export-history-meta">
                          <span className="compact-export-history-author">{message.author}</span>
                          <span className="compact-export-history-time">{message.time}</span>
                          {failed ? <span className="compact-export-history-status"><NekoIcon name="warning" className="nk-icon--xs" />{failedStatusLabel}</span> : null}
                          {streaming ? <span className="compact-export-history-status">...</span> : null}
                        </div>
                        <div className="compact-export-history-content">
                          {message.blocks.map((block, index) => (
                            <MessageBlockView
                              key={`${message.id}-${block.type}-${index}`}
                              interactive={!selectionEnabled}
                              presentation="bubble"
                              block={block}
                              message={message}
                              isStreaming={streaming}
                              onAction={onAction}
                            />
                          ))}
                          {exposureAnchorIds.has(message.id) ? (
                            <ScreenObservationExposure messages={allMessages} turnId={message.turnId}
                              interactive={!selectionEnabled} onAction={onAction} />
                          ) : null}
                        </div>
                      </div>
                      <MessageReactions message={message} />
                    </article>
                  );
                })}
                {thinking ? (
                  <article
                    className={clsx('compact-export-history-message is-assistant focus-thinking-history-row', {
                      'has-avatar': mode === 'chat',
                    })}
                    style={{ '--compact-history-bubble-max-ratio': 'calc(100% - 48px)' } as CSSProperties}
                    role="listitem"
                    data-message-role="assistant"
                    data-focus-thinking="true"
                  >
                    <div className="compact-export-history-bubble focus-thinking-history-bubble" data-neko-capture-mask="history">
                      <div className="compact-export-history-content">
                        <ThinkingDots label={thinkingLabel} />
                      </div>
                    </div>
                  </article>
                ) : null}
              </HistoryContent>
            ) : null}
          </div>
          {scrollbarHitVisible ? (
            <div
              className="compact-export-history-scrollbar-hit"
              data-compact-scrollbar-hit="true"
              style={{
                '--compact-history-scroll-thumb-top': `${scrollbarThumbState.top}px`,
                '--compact-history-scroll-thumb-height': `${scrollbarThumbState.height}px`,
              } as CSSProperties}
              aria-hidden="true"
              onWheel={handleScrollbarWheel}
              onPointerDown={handleScrollbarPointerDown}
              onPointerMove={handleScrollbarPointerMove}
              onPointerUp={finishScrollbarPointerDrag}
              onPointerCancel={finishScrollbarPointerDrag}
              onLostPointerCapture={finishScrollbarPointerDrag}
            />
          ) : null}
          {!practice && mode === 'chat' ? (
            <div className={`chat-clear-screen-tools${controlsOpen ? ' is-selecting' : ''}`}>
              <ClearChatScreenButton disabled={!historyInteractive || choiceLayerAbove || displayMessages.length === 0} />
            </div>
          ) : null}
          {mode === 'chat' && controlsOpen ? (
            <div
              className="compact-export-history-controls"
              role="group"
              aria-label={i18n('chat.exportConversation', 'Export Conversation')}
              aria-disabled={!historyInteractive}
              data-compact-export-controls-open="true"
              data-compact-hit-region={historyInteractive ? 'true' : undefined}
              data-compact-hit-region-id={historyInteractive ? 'history:controls' : undefined}
              data-compact-hit-region-kind={historyInteractive ? 'controls' : undefined}
            >
              <div className="compact-export-history-controls-content">
                <div className="compact-export-history-count" aria-live="polite">
                  {selectedCount}/{selectableCount}
                </div>
                <button type="button" className="compact-export-history-control" disabled={!historyInteractive || selectableCount <= 0} onClick={onSelectAll}>
                  {i18n('chat.exportSelectAll', 'Select All')}
                </button>
                <button type="button" className="compact-export-history-control" disabled={!historyInteractive || selectedCount <= 0} onClick={onClearSelection}>
                  {i18n('chat.exportSelectNone', 'Clear')}
                </button>
                <button type="button" className="compact-export-history-control" disabled={!historyInteractive || selectableCount <= 0} onClick={onInvertSelection}>
                  {i18n('chat.exportSelectInvert', 'Invert')}
                </button>
                <button
                  type="button"
                  className="compact-export-history-control compact-export-history-export"
                  disabled={!historyInteractive || (practice && selectedCount !== selectableCount)}
                  onClick={onRequestPreview}
                >
                  {i18n('chat.exportAction', 'Export')}
                </button>
              </div>
            </div>
          ) : null}
        </>
      )}
      </div>
    </section>
  );
}
