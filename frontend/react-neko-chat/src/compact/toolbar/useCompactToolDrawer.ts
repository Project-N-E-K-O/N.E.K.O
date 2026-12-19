import { useState, useEffect, useLayoutEffect, useMemo, useRef, useCallback } from 'react';
import type { AvatarToolEditorResultMessage } from '../../avatar-tools/manager/AvatarToolItemManager';
import type { useAvatarToolRuntime } from '../../avatar-tools/runtime';
import type { CompactToolbarHint } from './CompactToolHangers';
import type { CompactToolPopoverReserve } from './CompactToolPopover';
import type { CompactStickerPopoverView } from './CompactStickerPopover';
import type { CompactPluginPopoverView } from './CompactPluginPopover';
import { useCompactToolbarStickers } from './useCompactToolbarStickers';
import {
  getCompactToolbarDepth,
  getCompactToolbarLayout,
  getCompactToolbarVisibleLimit,
} from './compactToolbarGeometry';
import { useCompactToolbarInsets } from './useCompactToolbarInsets';
import {
  DAILY_GUIDE_TOOLBAR_IDS,
  isCompactPluginItemId,
  readStoredCompactToolbarIds,
  resolveCompactToolbarGuide,
  type CompactPluginToolbarItemId,
} from './compactToolbarItems';
import { useCompactToolbarPlugins } from './useCompactToolbarPlugins';
import { useCompactToolbar } from './useCompactToolbar';
import {
  COMPACT_ATTACHMENT_ROW_HEIGHT,
  chooseCompactGrowDirection,
  type CompactGrowDirection,
} from '../layout/compactSurfaceLayout';
import type { ChatMessage, ComposerAttachment } from '../../message-schema';
import type { LocalAvatarToolCatalog } from '../../avatar-tools/useLocalAvatarToolCatalog';
import type { ChatWindowProps } from '../../App';
import {
  COMPACT_GROW_EDGE_GAP,
  COMPACT_TOOL_DRAWER_TOGGLE_DEDUPE_MS,
  COMPACT_SURFACE_DEFAULT_WIDTH,
} from '../constants';
import type { DesktopCompactChoicePlacementLayout } from '../layout/desktop-layout';

type CompactToolDrawerOptions = {
  host: Pick<ChatWindowProps,
    | 'chatSurfaceMode' | 'onStickerOptimisticUpdate' | 'onStickerOptimisticDiscard' | 'onStickerBatchSubmit'
    | 'avatarToolMenuOpenRequest' | 'compactToolFanOpenRequest'
    | 'compactToolWheelRotateRequest' | 'compactToolWheelIndexRequest'>;
  messages: ChatMessage[];
  assistantName: string;
  isCompactSurface: boolean;
  catLocalTextOnly: boolean;
  theaterActive: boolean;
  composerHidden: boolean;
  composerDisabled: boolean;
  audioMessageActive: boolean;
  composerAttachments: ComposerAttachment[];
  translateEnabled: boolean;
  visitBar: ChatWindowProps['visitBar'];
  localAvatarToolCatalog: LocalAvatarToolCatalog;
  avatarToolRuntime: ReturnType<typeof useAvatarToolRuntime>;
  avatarToolManagerOpen: boolean;
  setAvatarToolManagerOpen: (open: boolean) => void;
  compactInputShellRef: React.RefObject<HTMLDivElement>;
  compactInputToolToggleRef: React.RefObject<HTMLButtonElement>;
  compactFrameRef: React.RefObject<HTMLDivElement>;
  compactGrowDirection: CompactGrowDirection;
  setCompactGrowDirection: (direction: CompactGrowDirection) => void;
  setCompactRoomBelow: (room: number) => void;
};

export function useCompactToolDrawer({
  host,
  messages,
  assistantName,
  isCompactSurface,
  catLocalTextOnly,
  theaterActive,
  composerHidden,
  composerDisabled,
  audioMessageActive,
  composerAttachments,
  translateEnabled,
  visitBar,
  localAvatarToolCatalog,
  avatarToolRuntime,
  avatarToolManagerOpen,
  setAvatarToolManagerOpen,
  compactInputShellRef,
  compactInputToolToggleRef,
  compactFrameRef,
  compactGrowDirection,
  setCompactGrowDirection,
  setCompactRoomBelow,
}: CompactToolDrawerOptions) {
  const {
    chatSurfaceMode = 'compact',
    onStickerOptimisticUpdate,
    onStickerOptimisticDiscard,
    onStickerBatchSubmit,
    avatarToolMenuOpenRequest = null,
    compactToolFanOpenRequest = null,
    compactToolWheelRotateRequest = null,
    compactToolWheelIndexRequest = null,
  } = host;
  const activeAvatarToolId = avatarToolRuntime.activeToolId;
  const clearActiveAvatarToolSelection = avatarToolRuntime.clearTool;

  // 键盘打开的：把焦点放到第一颗圆钮上
  const compactDrawerFocusFirstToolRef = useRef(false);
  // 挂在条外面的那一串按钮开着没有
  const [compactToolDrawerOpen, setCompactToolDrawerOpen] = useState(false);
  const compactToolDrawerOpenRef = useRef(false);
  // 正在整理（增减、换位置）
  const [compactToolbarEditing, setCompactToolbarEditing] = useState(false);
  const [compactToolPopoverId, setCompactToolPopoverId] = useState<'play' | 'watch' | 'sticker' | CompactPluginToolbarItemId | null>(null);
  const [compactPluginPopoverView, setCompactPluginPopoverView] = useState<CompactPluginPopoverView>('quick');
  const [compactStickerPopoverView, setCompactStickerPopoverView] = useState<CompactStickerPopoverView>('grid');
  const [compactStickerEditId, setCompactStickerEditId] = useState<string | null>(null);
  const [compactPopoverReserve, setCompactPopoverReserve] = useState<CompactToolPopoverReserve>({ above: 0, below: 0 });
  const [compactToolPopoverFromKeyboard, setCompactToolPopoverFromKeyboard] = useState(false);
  // 界面意图代次：记录每次面板切换或圆钮操作，防止早先异步请求的错误覆盖用户之后新打开的面板
  const compactPluginIntentSeqRef = useRef(0);
  const [compactExternalHint, setCompactExternalHint] = useState<CompactToolbarHint | null>(null);
  const compactExternalHintSeqRef = useRef(0);
  const pushCompactExternalHint = useCallback((text: string, warn = false) => {
    compactExternalHintSeqRef.current += 1;
    setCompactExternalHint({ key: compactExternalHintSeqRef.current, text, warn });
  }, []);
  const lastCompactToolDrawerToggleAtRef = useRef(0);
  const lastAvatarToolMenuOpenRequestIdRef = useRef('');
  const lastCompactToolFanOpenRequestIdRef = useRef('');
  const lastCompactToolWheelRotateRequestIdRef = useRef('');
  const lastCompactToolWheelIndexRequestIdRef = useRef('');

  // 条有多宽（量它的 effect 在下面）：一排放得下几颗按它算
  const [compactSurfaceMeasuredWidth, setCompactSurfaceMeasuredWidth] = useState(COMPACT_SURFACE_DEFAULT_WIDTH);
  const compactToolbarInsets = useCompactToolbarInsets(
    compactInputShellRef,
    compactToolDrawerOpen && compactGrowDirection === 'up',
    compactSurfaceMeasuredWidth,
  );
  // 往上挂、又让开了她身边那列以后，条窄得连引导要指的那几个都露不全：引导期间先不让
  const compactToolbarRoomyLimit = getCompactToolbarVisibleLimit(compactSurfaceMeasuredWidth);
  const compactToolbarInsetLimit = compactGrowDirection === 'up'
    ? getCompactToolbarVisibleLimit(compactSurfaceMeasuredWidth - compactToolbarInsets.left - compactToolbarInsets.right)
    : compactToolbarRoomyLimit;
  const compactToolbarTooNarrowForGuide = compactToolbarInsetLimit < DAILY_GUIDE_TOOLBAR_IDS.length;
  const [hasPinnedPluginsInToolbar, setHasPinnedPluginsInToolbar] = useState(
    () => (readStoredCompactToolbarIds()?.some(isCompactPluginItemId) ?? false),
  );
  const compactToolbarPlugins = useCompactToolbarPlugins({
    enabled: chatSurfaceMode !== 'full' && !catLocalTextOnly && !theaterActive,
    drawerOpen: compactToolDrawerOpen,
    editing: compactToolbarEditing,
    hasPinnedPlugins: hasPinnedPluginsInToolbar,
    lanlanName: assistantName || undefined,
  });
  const stickerFilePickerActiveRef = useRef(false);
  const [hostStickerTurnFlags, setHostStickerTurnFlags] = useState(() => ({
    speaking: false,
    voiceActive: false,
  }));
  useEffect(() => {
    let deferredTimer: number | null = null;
    const readHostFlags = () => {
      if (typeof window === 'undefined') return;
      const win = window as typeof window & {
        appState?: { isRecording?: boolean };
        appButtons?: { isAssistantSpeakingForSticker?: () => boolean };
      };
      const speaking = Boolean(win.appButtons?.isAssistantSpeakingForSticker?.());
      const voiceActive = Boolean(win.appState?.isRecording);
      setHostStickerTurnFlags(prev => (
        prev.speaking === speaking && prev.voiceActive === voiceActive ? prev : { speaking, voiceActive }
      ));
    };
    const handleHostTurnSignal = () => {
      readHostFlags();
      // 部分宿主标志（如 clearPendingAssistantTurnStart / assistantTurnCompletedId）在事件同拍后半段更新，下一拍再核对一次
      if (deferredTimer !== null) window.clearTimeout(deferredTimer);
      deferredTimer = window.setTimeout(() => {
        deferredTimer = null;
        readHostFlags();
      }, 0);
    };
    readHostFlags();
    const events = [
      'neko-sticker-turn-state',
      'neko-audio-stream-closed',
      'neko-assistant-turn-start',
      'neko-assistant-turn-end',
      'neko-assistant-speech-cancel',
      'neko:user-content-sent',
      'voice-input-lifecycle-changed',
    ];
    events.forEach(name => window.addEventListener(name, handleHostTurnSignal));
    return () => {
      if (deferredTimer !== null) window.clearTimeout(deferredTimer);
      events.forEach(name => window.removeEventListener(name, handleHostTurnSignal));
    };
  }, [compactToolPopoverId]);
  // 宿主 speaking 标志依赖 15s freshness 兜底：若期间未收到结束事件，在 speaking 期间轻量复查宿主状态避免贴纸无限排队
  useEffect(() => {
    if (!hostStickerTurnFlags.speaking) return undefined;
    const interval = window.setInterval(() => {
      const win = window as typeof window & {
        appState?: { isRecording?: boolean };
        appButtons?: { isAssistantSpeakingForSticker?: () => boolean };
      };
      const speaking = Boolean(win.appButtons?.isAssistantSpeakingForSticker?.());
      const voiceActive = Boolean(win.appState?.isRecording);
      setHostStickerTurnFlags(prev => (
        prev.speaking === speaking && prev.voiceActive === voiceActive ? prev : { speaking, voiceActive }
      ));
    }, 2000);
    return () => window.clearInterval(interval);
  }, [hostStickerTurnFlags.speaking]);
  const assistantStreamingForSticker = useMemo(
    () => messages.some(message => message.role === 'assistant' && message.status === 'streaming'),
    [messages],
  );
  const assistantSpeakingForSticker = assistantStreamingForSticker || hostStickerTurnFlags.speaking;
  const visitActiveForSticker = Boolean(visitBar && visitBar.tone === 'active');
  const visitRecipientForSticker = useMemo(() => {
    if (!visitActiveForSticker || !visitBar?.actions) return '';
    const pressed = visitBar.actions.find(
      action => (action.id === 'to_guest' || action.id === 'to_own') && action.pressed,
    );
    return pressed ? pressed.id : '';
  }, [visitActiveForSticker, visitBar]);
  const compactToolbarStickers = useCompactToolbarStickers({
    enabled: chatSurfaceMode !== 'full' && !catLocalTextOnly && !theaterActive,
    popoverOpen: compactToolPopoverId === 'sticker' && compactToolDrawerOpen,
    assistantSpeaking: assistantSpeakingForSticker,
    visitActive: visitActiveForSticker,
    visitRecipient: visitRecipientForSticker,
    voiceActive: hostStickerTurnFlags.voiceActive,
    characterKey: assistantName || '',
    onOptimisticUpdate: onStickerOptimisticUpdate,
    onOptimisticDiscard: onStickerOptimisticDiscard,
    onFlushBatch: (payload) => {
      const result = onStickerBatchSubmit?.(payload);
      return result as void | Promise<boolean | void>;
    },
  });
  const compactToolbarStickersRef = useRef(compactToolbarStickers);
  compactToolbarStickersRef.current = compactToolbarStickers;
  const availableToolbarPluginIds = useMemo(
    () => compactToolbarPlugins.plugins.map(plugin => plugin.id),
    [compactToolbarPlugins.plugins],
  );
  const {
    ids: compactToolbarIds,
    candidateIds: compactToolbarCandidateIds,
    guideActive: compactToolbarGuideActive,
    hasPinnedPlugins: compactToolbarHasPinnedPlugins,
    setGuide: setCompactToolbarGuide,
    change: changeCompactToolbar,
    applyEditorResult,
    deleteLocalTool,
  } = useCompactToolbar({
    catalog: localAvatarToolCatalog,
    pluginIds: availableToolbarPluginIds,
    translateEnabled,
    activeToolId: activeAvatarToolId,
    clearActiveTool: clearActiveAvatarToolSelection,
    managerOpen: avatarToolManagerOpen,
    visibleLimit: compactToolbarTooNarrowForGuide ? compactToolbarRoomyLimit : compactToolbarInsetLimit,
  });

  useEffect(() => {
    setHasPinnedPluginsInToolbar(compactToolbarHasPinnedPlugins);
  }, [compactToolbarHasPinnedPlugins]);

  const handleAvatarToolEditorResult = useCallback((result: AvatarToolEditorResultMessage) => {
    applyEditorResult(result);
    // 猫咪本地文字模式下道具入口整体隐藏，编辑器窗口回传的结果只落槽位，不把管理弹窗拉起来。
    if (!catLocalTextOnly) setAvatarToolManagerOpen(true);
  }, [applyEditorResult, catLocalTextOnly]);

  // 条有多宽（挂着的按钮按宽度定一排几颗）
  useLayoutEffect(() => {
    const shell = compactInputShellRef.current;
    if (!isCompactSurface || !shell) return undefined;
    const sync = () => {
      const width = shell.getBoundingClientRect().width;
      if (width > 0) setCompactSurfaceMeasuredWidth(current => (Math.abs(current - width) < 0.5 ? current : width));
    };
    sync();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(sync);
    observer.observe(shell);
    return () => observer.disconnect();
  }, [isCompactSurface]);

  // ── 挂在条外面的按钮（CompactToolHangers） ──────────────────────────────
  // 点右边的加号（打了字以后是圆钮左边那颗小加号）展开，下面放得下往下挂，放不下往上；只能点开，悬停不展开。
  // 它们是聊天条的一部分：点外面不收；Esc、再点一次加号、一次性的工具用完才收。
  // 从锚线量起：打字框（输入态）、「点进去打字」的透明按钮（字幕态）底边都钉在锚线上，不跟着玻璃往下长。
  // 外框在网页上不含往下长的那一截、桌面端含，量外框的话附件开着时会把它自己也算成占掉的地方
  const measureCompactSpaceBelow = useCallback(() => {
    const anchorRect = compactFrameRef.current
      ?.querySelector<HTMLElement>('.composer-input, .compact-chat-capsule-button')
      ?.getBoundingClientRect();
    const rect = anchorRect && anchorRect.height > 0 ? anchorRect : compactInputShellRef.current?.getBoundingClientRect();
    if (!rect || !(rect.height > 0)) return Number.POSITIVE_INFINITY;
    const layout = (window as typeof window & {
      __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
    }).__nekoDesktopCompactLayout;
    const windowY = Number(layout?.windowBounds?.y);
    const workAreaY = Number(layout?.workArea?.y);
    const workAreaHeight = Number(layout?.workArea?.height);
    if (Number.isFinite(windowY) && Number.isFinite(workAreaY) && Number.isFinite(workAreaHeight) && workAreaHeight > 0) {
      return workAreaY + workAreaHeight - (windowY + rect.bottom) - COMPACT_GROW_EDGE_GAP;
    }
    const viewportHeight = window.visualViewport?.height ?? window.innerHeight;
    return viewportHeight - rect.bottom - COMPACT_GROW_EDGE_GAP;
  }, []);

  const closeCompactToolDrawer = useCallback(() => {
    compactPluginIntentSeqRef.current += 1;
    setCompactToolPopoverId(null);
    setCompactToolbarEditing(false);
    // 引导临时补上的当场还回去：收起的动画照收起那一刻的样子播，马上又点开的看到的就是自己的那一串
    setCompactToolbarGuide(null);
    if (!compactToolDrawerOpenRef.current) return;
    compactDrawerFocusFirstToolRef.current = false;
    // 焦点还在那一串里（键盘在里面走）：收起后那些按钮都点不了，焦点交回现在露着的开关
    const hangers = compactInputShellRef.current?.querySelector('.compact-tool-hang');
    const focused = document.activeElement;
    if (hangers && focused instanceof HTMLElement && hangers.contains(focused)) {
      const plusOut = compactInputShellRef.current?.querySelector<HTMLButtonElement>('.compact-input-tool-plus[data-out="true"]');
      (plusOut ?? compactInputToolToggleRef.current)?.focus();
    }
    compactToolDrawerOpenRef.current = false;
    setCompactToolDrawerOpen(false);
  }, [setCompactToolbarGuide]);

  // 挂几颗（渲染时更新）：打开的那一刻按它要多少地方定往哪边长
  const compactToolbarCountRef = useRef(0);
  const openCompactToolDrawer = useCallback((options?: { ignoreDisabled?: boolean }) => {
    if (!isCompactSurface || composerHidden || catLocalTextOnly || theaterActive) return false;
    if (!options?.ignoreDisabled && composerDisabled) return false;
    if (compactToolDrawerOpenRef.current) return true;
    // 往哪边长在点开的那一刻定：已经有附件的话一起算，放不下就整块往上（附件跟着翻）
    const width = compactInputShellRef.current?.getBoundingClientRect().width || COMPACT_SURFACE_DEFAULT_WIDTH;
    const needed = getCompactToolbarDepth(getCompactToolbarLayout({
      width,
      count: compactToolbarCountRef.current,
      direction: 'down',
      glassEdge: composerAttachments.length > 0 ? COMPACT_ATTACHMENT_ROW_HEIGHT : 0,
    }));
    const room = Math.floor(measureCompactSpaceBelow());
    setCompactRoomBelow(room);
    setCompactGrowDirection(chooseCompactGrowDirection(room, needed));
    compactToolDrawerOpenRef.current = true;
    setCompactToolDrawerOpen(true);
    return true;
  }, [
    catLocalTextOnly,
    composerAttachments.length,
    composerDisabled,
    composerHidden,
    isCompactSurface,
    measureCompactSpaceBelow,
    theaterActive,
  ]);

  const toggleCompactToolDrawer = useCallback((options?: { keyboard?: boolean }) => {
    lastCompactToolDrawerToggleAtRef.current = Date.now();
    if (compactToolDrawerOpenRef.current) {
      closeCompactToolDrawer();
      return;
    }
    // 键盘（Enter / 空格）打开：焦点直接放到第一颗上；鼠标点开不动焦点
    if (openCompactToolDrawer() && options?.keyboard) compactDrawerFocusFirstToolRef.current = true;
  }, [closeCompactToolDrawer, openCompactToolDrawer]);

  // 按钮用不了的时候收起来（打了字照样能开，不因为有字就收）。新手引导锁着输入区、又要指着按钮说话时不收
  useEffect(() => {
    if (!compactToolDrawerOpen) return;
    const shouldCloseForDisabled = composerDisabled && !compactToolbarGuideActive;
    if (!isCompactSurface || composerHidden || catLocalTextOnly || theaterActive || audioMessageActive || shouldCloseForDisabled) {
      closeCompactToolDrawer();
    }
  }, [
    audioMessageActive,
    catLocalTextOnly,
    closeCompactToolDrawer,
    compactToolDrawerOpen,
    compactToolbarGuideActive,
    composerDisabled,
    composerHidden,
    isCompactSurface,
    theaterActive,
  ]);

  useEffect(() => {
    if (!compactToolDrawerOpen) return undefined;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing) return;
      // 管理道具的弹窗开着：这一下归弹窗
      if (avatarToolManagerOpen) return;
      // 一层一层退：先关小面板，再退出整理，再放下手上的道具，再收起
      if (compactToolPopoverId) {
        setCompactToolPopoverId(null);
        return;
      }
      if (compactToolbarEditing) {
        setCompactToolbarEditing(false);
        return;
      }
      if (activeAvatarToolId) {
        clearActiveAvatarToolSelection({ insideHostWindow: true });
        return;
      }
      closeCompactToolDrawer();
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [
    activeAvatarToolId,
    avatarToolManagerOpen,
    clearActiveAvatarToolSelection,
    closeCompactToolDrawer,
    compactToolDrawerOpen,
    compactToolPopoverId,
    compactToolbarEditing,
  ]);

  useEffect(() => {
    const request = avatarToolMenuOpenRequest;
    if (!request || !request.id || request.id === lastAvatarToolMenuOpenRequestIdRef.current) return;
    const requestId = request.id;
    lastAvatarToolMenuOpenRequestIdRef.current = requestId;
    // 以前这个请求把抽屉翻到「道具」那一页；现在道具直接挂在外面，打开那一串、把引导要指的补上就是了。
    // 「关」不做事：引导讲完道具接着讲别的，这一串还要开着，收不收听下面那个请求的
    if (!request.open) return;
    if (!openCompactToolDrawer({ ignoreDisabled: true })) return;
    setCompactToolPopoverId(null);
    setCompactToolbarEditing(false);
    clearActiveAvatarToolSelection();
    const guide = resolveCompactToolbarGuide(typeof request.reason === 'string' ? request.reason : '');
    if (guide) setCompactToolbarGuide(guide);
  }, [avatarToolMenuOpenRequest, clearActiveAvatarToolSelection, openCompactToolDrawer, setCompactToolbarGuide]);

  // 宿主、新手引导、桌面壳发来的「打开工具」请求。只能点开：
  //   桌面壳围着圆钮发的请求（desktop-compact-tool-toggle 开头）只认点击（-click），其余一律不理——
  //   壳的悬停那条路没带原因时默认就叫 desktop-compact-tool-toggle，后缀也不止 pointerover / pointermove / mousemove / hover 几种；
  //   壳在 Niri 下把圆钮的点击转成请求（desktop-compact-tool-toggle-click），当成点了一下：开着就收、收着就开；
  //   壳紧跟着补发的同一次点击（:input-ready）不再算一次。其余来源（引导等）就是「打开」。
  useEffect(() => {
    const request = compactToolFanOpenRequest;
    if (!request || !request.id || request.id === lastCompactToolFanOpenRequestIdRef.current) return;
    lastCompactToolFanOpenRequestIdRef.current = request.id;
    const reason = typeof request.reason === 'string' ? request.reason : '';
    if (!request.open) {
      closeCompactToolDrawer();
      return;
    }
    if (reason.endsWith(':input-ready')) return;
    if (reason.startsWith('desktop-compact-tool-toggle') && !reason.startsWith('desktop-compact-tool-toggle-click')) return;
    if (/pointerover|pointermove|mousemove|hover/.test(reason)) return;
    if (reason.startsWith('desktop-compact-tool-toggle-click')) {
      if (Date.now() - lastCompactToolDrawerToggleAtRef.current < COMPACT_TOOL_DRAWER_TOGGLE_DEDUPE_MS) return;
      toggleCompactToolDrawer();
      return;
    }
    // 引导打开的：把它要指的那几个临时补上（收起来就恢复，不动用户存的）
    if (openCompactToolDrawer({ ignoreDisabled: true })) {
      setCompactToolPopoverId(null);
      setCompactToolbarEditing(false);
      setCompactToolbarGuide(resolveCompactToolbarGuide(reason));
    }
  }, [closeCompactToolDrawer, compactToolFanOpenRequest, openCompactToolDrawer, setCompactToolbarGuide, toggleCompactToolDrawer]);

  // 「转到第几个工具」「转几格」是轮盘时代的请求，现在按钮都摆着：
  //   「转到第几个」只是恢复轮盘的位置（引导结束时会发），不做事；「转几格」是要让人看到某个工具，当成「打开」。
  useEffect(() => {
    const request = compactToolWheelIndexRequest;
    if (!request || !request.id) return;
    lastCompactToolWheelIndexRequestIdRef.current = request.id;
  }, [compactToolWheelIndexRequest]);

  useEffect(() => {
    const request = compactToolWheelRotateRequest;
    if (!request || !request.id || request.id === lastCompactToolWheelRotateRequestIdRef.current) return;
    lastCompactToolWheelRotateRequestIdRef.current = request.id;
    openCompactToolDrawer({ ignoreDisabled: true });
  }, [compactToolWheelRotateRequest, openCompactToolDrawer]);

  const compactToolDrawerBlocked = composerHidden || audioMessageActive || catLocalTextOnly || theaterActive;
  const compactDrawerShown = compactToolDrawerOpen && !compactToolDrawerBlocked;
  // 引导开着、输入区禁用时不让整理：正整理到一半也一样，引导补的那几个不能存进用户的清单
  const compactToolbarEditable = !composerDisabled && !compactToolbarGuideActive;
  const compactToolbarEditingShown = compactToolbarEditing && compactDrawerShown && compactToolbarEditable;
  const focusFirstCompactToolOnOpen = useCallback(() => {
    const wanted = compactDrawerFocusFirstToolRef.current;
    compactDrawerFocusFirstToolRef.current = false;
    return wanted;
  }, []);

  // A character change also invalidates popovers and hints still waiting for an older plugin action.
  useLayoutEffect(() => {
    compactPluginIntentSeqRef.current += 1;
  }, [assistantName]);

  return {
    compactToolDrawerOpen,
    compactToolDrawerOpenRef,
    compactToolbarEditing,
    setCompactToolbarEditing,
    compactToolPopoverId,
    setCompactToolPopoverId,
    compactPluginPopoverView,
    setCompactPluginPopoverView,
    compactStickerPopoverView,
    setCompactStickerPopoverView,
    compactStickerEditId,
    setCompactStickerEditId,
    compactPopoverReserve,
    setCompactPopoverReserve,
    compactToolPopoverFromKeyboard,
    setCompactToolPopoverFromKeyboard,
    compactPluginIntentSeqRef,
    compactExternalHint,
    pushCompactExternalHint,
    compactSurfaceMeasuredWidth,
    compactToolbarInsets,
    compactToolbarTooNarrowForGuide,
    compactToolbarPlugins,
    stickerFilePickerActiveRef,
    hostStickerTurnFlags,
    visitActiveForSticker,
    compactToolbarStickers,
    compactToolbarStickersRef,
    compactToolbarIds,
    compactToolbarCandidateIds,
    compactToolbarGuideActive,
    changeCompactToolbar,
    deleteLocalTool,
    handleAvatarToolEditorResult,
    measureCompactSpaceBelow,
    closeCompactToolDrawer,
    compactToolbarCountRef,
    toggleCompactToolDrawer,
    compactDrawerShown,
    compactToolbarEditable,
    compactToolbarEditingShown,
    focusFirstCompactToolOnOpen,
  };
}

export type CompactToolDrawerState = ReturnType<typeof useCompactToolDrawer>;
