import { openBrowserPairing } from './browser/BrowserPairing';
import { usePractice, practicePanel } from './practice';
import ExportHistoryPanel from './messages/ExportHistoryPanel';
import { ClearChatScreenButton } from './messages/ChatScreenVisibility';
import { LifeSurface } from './life/LifeSurface';
/**
 * Full-window chat surface. Its history, composer and responsive layout remain
 * independent from Compact Chat, while avatar-tool selection delegates to the
 * shared catalog, runtime and visual layer.
 */
import {
  useState,
  useEffect,
  useMemo,
  useRef,
  useCallback,
  type CSSProperties,
} from 'react';
import MessageList from './full/MessageList';
import MessageBubble from './full/MessageBubble';
import { SeatReplyHint, seatReplyCopy } from './composer/SeatReplyHint';
import { isStoryPrompt, storyActionIds, useAfterChat } from './composer/AfterChatIdeas';
import MiniGameInvitePrompt, { MiniGameInviteResolutionRow, MiniGameInviteRow } from './messages/invitations/MiniGameInvitePrompt';
import {
  useMiniGameInviteResolutionRecorder,
  useMiniGameInviteResolutions,
} from './messages/invitations/miniGameInviteResolutions';
import { i18n } from './i18n';
import { NekoIcon } from './ui/NekoIcon';
import { useFocusGlow } from './ui/useFocusGlow';
import AvatarToolItemManager, {
  type AvatarToolEditorResultMessage,
  type AvatarToolManagerAnchorRect,
} from './avatar-tools/manager/AvatarToolItemManager';
import AvatarToolVisuals from './avatar-tools/presentation';
import { useAvatarToolRuntime } from './avatar-tools/runtime';
import { useLocalAvatarToolCatalog } from './avatar-tools/useLocalAvatarToolCatalog';
import { useAvatarToolSurfaceSlots } from './avatar-tools/useAvatarToolSurfaceSlots';
import {
  getAvatarToolItemLabel,
  resolveAvatarToolMenuIconVisual,
  type AvatarToolId,
  type AvatarToolItem,
} from './avatar-tools/selection';
import { useGuideChatButtonLock } from './composer/useGuideChatButtonLock';
import { claimOrdinaryDraftRestore } from './composer/theaterDraftRestore';
import {
  type ChatMessage,
  type MessageAction,
  type ChatWindowSchemaProps,
  type ComposerSubmitPayload,
  type ComposerAttachment,
  type AvatarInteractionPayload,
  type AvatarToolStatePayload,
  type GalgameOption,
  type ChoiceOption,
  type ChoicePromptSource,
} from './message-schema';

type FullChatSurfaceOmittedSchemaKeys =
  | 'chatSurfaceMode'
  | 'compactChatState'
  | 'compactMinimizeCancelSeq'
  | 'compactUnfoldFrom'
  | 'compactInputLocked'
  | 'goodbyeComposerHidden'
  | 'compactToolDrawerOpenRequest'
  | 'compactToolFanOpenRequest'
  | 'compactHistoryOpenRequest'
  | 'onCompactChatStateChange'
  | 'onCompactMinimizeRequest'
  | 'onCompactUnfoldPainted'
  | 'onExportConversationClick';

export type FullChatSurfaceProps = Omit<ChatWindowSchemaProps, FullChatSurfaceOmittedSchemaKeys> & {
  chatSurfaceMode?: 'full';
  audioMessageControl?: import('react').ReactNode;
  audioMessageActive?: boolean;
  onMessageAction?: (message: ChatMessage, action: MessageAction) => void;
  onComposerImportImage?: () => void;
  onComposerScreenshot?: () => void;
  onComposerRemoveAttachment?: (attachmentId: ComposerAttachment['id']) => void;
  onComposerSubmit?: (payload: ComposerSubmitPayload) => void;
  onAvatarInteraction?: (payload: AvatarInteractionPayload) => void;
  onAvatarToolStateChange?: (payload: AvatarToolStatePayload) => void;
  onJukeboxClick?: () => void;
  onTranslateToggle?: () => void;
  onGalgameModeToggle?: () => void;
  onGalgameOptionSelect?: (option: GalgameOption) => void;
  // ChoicePrompt remains part of ChatWindowSchemaProps. Keep the legacy galgame
  // callback path until the host fully migrates to the shared choice slot.
  onChoiceSelect?: (option: ChoiceOption, source: ChoicePromptSource) => void;
  onVisitBarAction?: (actionId: string) => void;
};

const defaultMessages: ChatMessage[] = [];

// Use the same current portrait as an ordinary icebreaker reply. The desktop
// host can still be restoring its model when the conversation opens.
function openingAvatar() {
  try {
    return (window as Window & {
      appChatAvatar?: { getCurrentAvatarDataUrl?(): string };
    }).appChatAvatar?.getCurrentAvatarDataUrl?.() || undefined;
  } catch {
    return undefined;
  }
}

type ToolIconItem = AvatarToolItem;

function getToolItemLabel(item: ToolIconItem): string {
  return getAvatarToolItemLabel(item);
}

export default function FullChatSurface(ordinary: FullChatSurfaceProps) {
  const practice = usePractice();
  const {
  audioMessageControl,
  audioMessageActive = false,
  title = i18n('chat.title', 'N.E.K.O Chat'),
  iconSrc = '/static/icons/chat_icon.png',
  messages = defaultMessages,
  userName = '',
  assistantName = '',
  inputPlaceholder = i18n('chat.textInputPlaceholder', 'Type a message...'),
  sendButtonLabel = i18n('chat.send', 'Send'),
  chatWindowAriaLabel = i18n('chat.reactWindowAriaLabel', 'Neko chat window'),
  messageListAriaLabel = i18n('chat.messageListAriaLabel', 'Chat messages'),
  composerToolsAriaLabel = i18n('chat.composerToolsAriaLabel', 'Composer tools'),
  composerHidden = false,
  composerDisabled = false,
  catLocalTextOnly = false,
  chatSurfaceMode = 'full',
  composerAttachments = [],
  composerAttachmentsAriaLabel = i18n('chat.pendingImagesAriaLabel', 'Pending attachments'),
  importImageButtonLabel = i18n('chat.importImage', 'Import Image'),
  screenshotButtonLabel = i18n('chat.screenshot', 'Screenshot'),
  importImageButtonAriaLabel,
  screenshotButtonAriaLabel,
  removeAttachmentButtonAriaLabel = i18n('chat.removePendingImage', 'Remove image'),
  failedStatusLabel = i18n('chat.messageFailed', 'Failed'),
  jukeboxButtonLabel = i18n('chat.jukeboxLabel', 'Jukebox'),
  jukeboxButtonAriaLabel = i18n('chat.jukebox', 'Jukebox'),
  translateEnabled = false,
  translateButtonLabel = i18n('subtitle.enable', 'Subtitle Translation'),
  translateButtonAriaLabel,
  galgameModeEnabled = false,
  galgameOptions = [],
  galgameOptionsLoading = false,
  galgameToggleButtonLabel = i18n('chat.galgameToggle', 'GalGame Mode'),
  galgameToggleButtonAriaLabel,
  galgameLoadingLabel = i18n('chat.galgameLoading', 'Generating options...'),
  onMessageAction,
  onComposerImportImage,
  onComposerScreenshot,
  onComposerRemoveAttachment,
  onComposerSubmit,
  onAvatarInteraction,
  onAvatarToolStateChange,
  onJukeboxClick,
  onTranslateToggle,
  onGalgameModeToggle,
  onGalgameOptionSelect,
  choicePrompt = null,
  onChoiceSelect,
  visitBar = null,
  onVisitBarAction,
  theaterPresentation,
  rollbackDraft,
  _rollbackKey,
  _avatarToolDeactivationKey,
  }: FullChatSurfaceProps = practice ? practice.props : ordinary;
  const localAvatarToolCatalog = useLocalAvatarToolCatalog();
  const toolIconItems = localAvatarToolCatalog.registry.items;

  const [draft, setDraft] = useState('');
  const [catDraft, setCatDraft] = useState('');
  const visibleDraft = practice ? practice.s.draft : catLocalTextOnly ? catDraft : draft;
  const [ordinaryMenu, setToolMenuOpen] = useState(false);
  const toolMenuOpen = practice ? practice.s.drawer && ['lollipop','paw','drop','tools'].includes(practice.action) : ordinaryMenu;
  const [avatarToolManagerOpen, setAvatarToolManagerOpen] = useState(false);
  const [avatarToolManagerAnchorRect, setAvatarToolManagerAnchorRect] = useState<AvatarToolManagerAnchorRect | null>(null);
  // Collapse the right-side tools into an overflow menu when the composer gets
  // narrow, while preserving the exit and re-entry animations for the tool row.
  type ComposerLayout = 'expanded' | 'collapsing' | 'compact' | 'expanding';
  const [composerLayout, setComposerLayout] = useState<ComposerLayout>('expanded');
  const showRightTools = composerLayout === 'expanded' || composerLayout === 'collapsing';
  const [collapseFromWidth, setCollapseFromWidth] = useState<number | null>(null);
  const [overflowMenuOpen, setOverflowMenuOpen] = useState(false);
  const [composerBottomBarNode, setComposerBottomBarNode] = useState<HTMLDivElement | null>(null);
  const appShellRef = useRef<HTMLElement | null>(null);
  const composerInputRef = useRef<HTMLTextAreaElement | null>(null);
  const toolMenuRef = useRef<HTMLDivElement | null>(null);
  const composerToolsRightRef = useRef<HTMLDivElement | null>(null);
  const composerLayoutRef = useRef<ComposerLayout>('expanded');
  const overflowMenuRef = useRef<HTMLDivElement | null>(null);
  // Full Chat owns its focus-state subscription because it is mounted as a
  // separate surface and does not receive Compact Chat's local focus state.
  const [focusActive, setFocusActive] = useState(false);
  // 凝神 thinking-dots pulse — mirrors the compact surface (App.tsx).
  const [focusThinking, setFocusThinking] = useState(false);
  const submittingRef = useRef(false);
  const lastRollbackKeyRef = useRef('');
  const hasComposerPayload = visibleDraft.trim().length > 0
    || (!catLocalTextOnly && composerAttachments.length > 0);
  const composerInteractionsDisabled = composerDisabled || composerHidden;
  const canSubmit = !composerInteractionsDisabled && hasComposerPayload;
  const guideChatButtonsLocked = useGuideChatButtonLock();
  const avatarToolRuntime = useAvatarToolRuntime({
    composerHidden,
    composerDisabled,
    interactionDisabled: !!practice || guideChatButtonsLocked,
    deactivationKey: _avatarToolDeactivationKey,
    onInteraction: onAvatarInteraction,
    onStateChange: onAvatarToolStateChange,
    getToolLabel: getToolItemLabel,
    avatarName: assistantName,
    onDeactivate: () => setToolMenuOpen(false),
    registry: localAvatarToolCatalog.registry,
  });
  const activeAvatarToolId = practice ? practice.tool : avatarToolRuntime.activeToolId;
  const activeToolItem = practice ? toolIconItems.find(item => item.id === practice.tool) : avatarToolRuntime.activeTool;
  const effectiveToolVariant = avatarToolRuntime.effectiveVariant;
  const clearAvatarTool = avatarToolRuntime.clearTool;
  const selectAvatarTool = avatarToolRuntime.selectTool;
  const {
    activeToolIds: activeAvatarToolIds,
    saveSlots,
    applyEditorResult,
    deleteLocalTool,
  } = useAvatarToolSurfaceSlots({
    catalog: localAvatarToolCatalog,
    activeToolId: activeAvatarToolId,
    clearActiveTool: clearAvatarTool,
    managerOpen: avatarToolManagerOpen,
    surface: 'full',
  });
  const configuredToolIconItems = useMemo(() => {
    const availableById = new Map(toolIconItems.map(item => [item.id, item]));
    return activeAvatarToolIds
      .map(toolId => availableById.get(toolId))
      .filter((item): item is AvatarToolItem => !!item);
  }, [activeAvatarToolIds, toolIconItems]);

  const handleAvatarToolManagerSave = useCallback((toolIds: AvatarToolId[]) => {
    saveSlots(toolIds);
    setAvatarToolManagerOpen(false);
    setAvatarToolManagerAnchorRect(null);
  }, [saveSlots]);

  const handleAvatarToolEditorResult = useCallback((result: AvatarToolEditorResultMessage) => {
    applyEditorResult(result);
    // 输入区隐藏或猫咪本地文字模式下道具入口不可见，编辑器回传的结果只落槽位，不拉起管理弹窗。
    if (!catLocalTextOnly && !composerHidden) setAvatarToolManagerOpen(true);
  }, [applyEditorResult, catLocalTextOnly, composerHidden]);

  // Rollback draft when host signals a RESPONSE_TOO_LONG error
  // Use _rollbackKey for dedup. It changes on every rollbackLastDraft() call
  // and stays the same across intermediate renderWindow() calls, so the rollback
  // is applied exactly once regardless of how many times renderWindow fires.
  useEffect(() => {
    if (rollbackDraft && _rollbackKey && _rollbackKey !== lastRollbackKeyRef.current) {
      lastRollbackKeyRef.current = _rollbackKey;
      if (!draft || draft.trim() === '') {
        setDraft(rollbackDraft);
      }
    }
  }, [rollbackDraft, _rollbackKey, draft]);

  useEffect(() => {
    const restore = theaterPresentation?.ordinaryDraftRestore;
    // full 与 compact 是独立组件并各自持有草稿；退出剧场切回 full 时由先挂载的一方消费，
    // 已消费的 id 在模块级共享，之后的 full↔compact 切换不再重复填回。
    if (!restore || !claimOrdinaryDraftRestore(restore.id)) return;
    setDraft(restore.text);
  }, [theaterPresentation?.ordinaryDraftRestore]);

  useEffect(() => {
    const markImage = (img: HTMLImageElement) => {
      img.draggable = false;
      img.setAttribute('draggable', 'false');
    };

    const markImages = (root: ParentNode | HTMLImageElement = document) => {
      if (root instanceof HTMLImageElement) {
        markImage(root);
        return;
      }
      root.querySelectorAll?.<HTMLImageElement>('img').forEach(markImage);
    };

    const handleDragStart = (event: DragEvent) => {
      if (event.target instanceof HTMLImageElement) {
        event.preventDefault();
      }
    };

    markImages(document);
    document.addEventListener('dragstart', handleDragStart, true);

    const observer = new MutationObserver((mutations) => {
      mutations.forEach((mutation) => {
        mutation.addedNodes.forEach((node) => {
          if (node instanceof Element) {
            markImages(node);
          }
        });
      });
    });
    observer.observe(document.documentElement, { childList: true, subtree: true });

    return () => {
      observer.disconnect();
      document.removeEventListener('dragstart', handleDragStart, true);
    };
  }, []);

  const resolvedImportImageAriaLabel = importImageButtonAriaLabel || importImageButtonLabel;
  const resolvedScreenshotAriaLabel = screenshotButtonAriaLabel || screenshotButtonLabel;
  const resolvedTranslateAriaLabel = translateButtonAriaLabel || translateButtonLabel;
  const resolvedGalgameAriaLabel = galgameToggleButtonAriaLabel || galgameToggleButtonLabel;
  // ChoicePrompt and galgame options share the same composer-anchored slot.
  // The transient invite should win when both are present so we do not stack
  // two button groups in the composer.
  const choiceInteractionsAllowed = !composerHidden && !catLocalTextOnly;
  const choicePromptHasOptions = choiceInteractionsAllowed
    && !!(choicePrompt && choicePrompt.options.length > 0);
  const story = isStoryPrompt(choicePrompt) ? choicePrompt : null;
  const seatReply = choicePromptHasOptions && !composerInteractionsDisabled && !guideChatButtonsLocked
    && !theaterPresentation?.active ? seatReplyCopy(choicePrompt) : null;
  const activeInvitePrompt = choicePromptHasOptions && choicePrompt.source === 'mini_game_invite' ? choicePrompt : null;
  const inviteResolutions = useMiniGameInviteResolutions();
  const recordInviteResolution = useMiniGameInviteResolutionRecorder(activeInvitePrompt ? activeInvitePrompt.sessionId || '' : null);
  const galgameOptionsVisible =
    choiceInteractionsAllowed && galgameModeEnabled && !choicePromptHasOptions
    && (galgameOptionsLoading || galgameOptions.length > 0);
  const { afterIdeas, activeStory, storySlot, selectStory } = useAfterChat({
    prompt: choicePrompt, onChoiceSelect, submitting: submittingRef,
    input: composerInputRef, hasDraft: draft.length > 0, setDraft,
    busy: !!practice || composerInteractionsDisabled || guideChatButtonsLocked || audioMessageActive ||
      catLocalTextOnly || !!theaterPresentation?.active || galgameOptionsLoading ||
      galgameOptions.length > 0 || !!visitBar || composerAttachments.length > 0 ||
      toolMenuOpen || overflowMenuOpen || avatarToolManagerOpen,
  });
  const choiceLayerOpen = choicePromptHasOptions || galgameOptionsVisible || !!afterIdeas;
  const surfaceModeClassName = `chat-surface-mode-${chatSurfaceMode}`;
  const emojiButtonAriaLabel = i18n('chat.emojiButtonAriaLabel', 'Emoji');
  const toolIconsAriaLabel = i18n('chat.toolIconsAriaLabel', 'Tool icons');
  const clearAvatarToolAriaLabel = i18n('chat.clearAvatarToolAriaLabel', '取消道具');
  const overflowMenuAriaLabel = i18n('chat.composerOverflowMenu', '更多工具');
  const activeToolMenuVisual = activeToolItem
    ? resolveAvatarToolMenuIconVisual(activeToolItem, effectiveToolVariant)
    : null;
  const activeToolLabel = activeToolItem ? getToolItemLabel(activeToolItem) : '';
  const selectedEmojiButtonAriaLabel = activeToolItem
    ? `${emojiButtonAriaLabel}: ${activeToolLabel}`
    : emojiButtonAriaLabel;

  // Focus 凝神 indicator: reflect backend enter/exit. Mirrors the compact
  // surface's subscription (App.tsx) — app-websocket.js translates the
  // `focus_state` ws message into this `neko-focus-state` event.
  useEffect(() => {
    const handleFocusState = (event: Event) => {
      const detail = (event as CustomEvent<{ active?: boolean }>).detail;
      setFocusActive(Boolean(detail && detail.active));
    };
    window.addEventListener('neko-focus-state', handleFocusState);
    return () => {
      window.removeEventListener('neko-focus-state', handleFocusState);
    };
  }, []);

  // 凝神 thinking-dots: show a "…" bubble at the tail of the history while a
  // Focus turn is thinking-on but hasn't emitted visible content yet.
  useEffect(() => {
    const handleThinking = (event: Event) => {
      const detail = (event as CustomEvent<{ active?: boolean }>).detail;
      setFocusThinking(Boolean(detail && detail.active));
    };
    const handleFocusState = (event: Event) => {
      const detail = (event as CustomEvent<{ active?: boolean }>).detail;
      if (!(detail && detail.active)) setFocusThinking(false);
    };
    window.addEventListener('neko-focus-thinking', handleThinking);
    window.addEventListener('neko-focus-state', handleFocusState);
    return () => {
      window.removeEventListener('neko-focus-thinking', handleThinking);
      window.removeEventListener('neko-focus-state', handleFocusState);
    };
  }, []);

  // Focus 凝神 edge glow: charge-driven, scaled on the app-shell via CSS vars.
  useFocusGlow(appShellRef);

  const handleComposerBottomBarRef = useCallback((node: HTMLDivElement | null) => {
    setComposerBottomBarNode(prev => (prev === node ? prev : node));
  }, []);

  useEffect(() => {
    if (!catLocalTextOnly) return;
    setToolMenuOpen(false);
    setAvatarToolManagerOpen(false);
    setAvatarToolManagerAnchorRect(null);
    setOverflowMenuOpen(false);
    clearAvatarTool();
  }, [catLocalTextOnly, clearAvatarTool]);

  useEffect(() => {
    if (!composerHidden) return;
    setToolMenuOpen(false);
    setAvatarToolManagerOpen(false);
    setAvatarToolManagerAnchorRect(null);
  }, [composerHidden]);

  useEffect(() => {
    if (!catLocalTextOnly) setCatDraft('');
  }, [catLocalTextOnly]);

  useEffect(() => {
    if (!toolMenuOpen) return;

    const closeMenuOnOutsideClick = (event: MouseEvent) => {
      const menuNode = toolMenuRef.current;
      if (!menuNode) return;
      if (menuNode.contains(event.target as Node)) return;
      setToolMenuOpen(false);
    };

    const closeMenuOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setToolMenuOpen(false);
      }
    };

    document.addEventListener('mousedown', closeMenuOnOutsideClick);
    document.addEventListener('keydown', closeMenuOnEscape);
    return () => {
      document.removeEventListener('mousedown', closeMenuOnOutsideClick);
      document.removeEventListener('keydown', closeMenuOnEscape);
    };
  }, [toolMenuOpen]);

  useEffect(() => {
    composerLayoutRef.current = composerLayout;
  }, [composerLayout]);

  useEffect(() => {
    const target = composerBottomBarNode;
    if (!target || typeof ResizeObserver === 'undefined') return;
    const COMPACT_THRESHOLD = 300;
    const observer = new ResizeObserver(entries => {
      for (const entry of entries) {
        const wantCompact = entry.contentRect.width < COMPACT_THRESHOLD;
        // 在 expanded -> collapsing 这一刻抓取右侧按钮组的当前像素宽度，
        // 同一批 setState 会和 layout 切换一起 commit，使 .is-leaving 与
        // --collapse-from-width 同时生效；用 offsetWidth 避免受 scaleX 动画影响。
        if (wantCompact && composerLayoutRef.current === 'expanded' && composerToolsRightRef.current) {
          const node = composerToolsRightRef.current;
          const w = Math.max(node.offsetWidth, node.scrollWidth);
          if (w > 0) setCollapseFromWidth(w);
        }
        setComposerLayout(prev => {
          if (wantCompact) {
            if (prev === 'expanded') return 'collapsing';
            if (prev === 'expanding') return 'compact';
            return prev;
          } else {
            if (prev === 'compact') return 'expanding';
            if (prev === 'collapsing') return 'expanded';
            return prev;
          }
        });
      }
    });
    observer.observe(target);
    return () => observer.disconnect();
  }, [composerBottomBarNode]);

  useEffect(() => {
    if (!composerBottomBarNode) return;
    if (composerBottomBarNode.getBoundingClientRect().width >= 300) {
      setComposerLayout(prev => (
        prev === 'compact' || prev === 'collapsing' ? 'expanded' : prev
      ));
    }
  }, [composerBottomBarNode]);

  // 收起/展开动画跑完后切到稳态；时长与 styles.css 中的 keyframes 对齐。
  // prefers-reduced-motion 下动画被关闭，延迟归零避免停留在过渡态。
  useEffect(() => {
    const prefersReducedMotion =
      typeof window !== 'undefined'
      && typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (composerLayout === 'collapsing') {
      const timerId = window.setTimeout(() => {
        setComposerLayout(prev => (prev === 'collapsing' ? 'compact' : prev));
      }, prefersReducedMotion ? 0 : 270);
      return () => window.clearTimeout(timerId);
    }
    if (composerLayout === 'expanding') {
      const timerId = window.setTimeout(() => {
        setComposerLayout(prev => (prev === 'expanding' ? 'expanded' : prev));
      }, prefersReducedMotion ? 0 : 220);
      return () => window.clearTimeout(timerId);
    }
    return undefined;
  }, [composerLayout]);

  useEffect(() => {
    if (composerLayout !== 'compact') setOverflowMenuOpen(false);
  }, [composerLayout]);

  // 溢出菜单的外部点击 / Esc 关闭
  useEffect(() => {
    if (!overflowMenuOpen) return;
    const closeOnOutsideClick = (event: MouseEvent) => {
      const node = overflowMenuRef.current;
      if (!node) return;
      if (node.contains(event.target as Node)) return;
      setOverflowMenuOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOverflowMenuOpen(false);
    };
    document.addEventListener('mousedown', closeOnOutsideClick);
    document.addEventListener('keydown', closeOnEscape);
    return () => {
      document.removeEventListener('mousedown', closeOnOutsideClick);
      document.removeEventListener('keydown', closeOnEscape);
    };
  }, [overflowMenuOpen]);

  function submitDraft(submitMethod: ComposerSubmitPayload['submitMethod'] = 'button') {
    if (composerInteractionsDisabled) return;
    if (submittingRef.current) return;
    const text = visibleDraft.trim();
    if (practice) return practice.submit(text, submitMethod);
    if (!text && (catLocalTextOnly || composerAttachments.length === 0)) return;
    if (!story?.story.ending && !catLocalTextOnly && !composerAttachments.length && openBrowserPairing(text)) {
      setDraft('');
      return;
    }
    submittingRef.current = true;
    try {
      if (story?.story.ending && !catLocalTextOnly && !theaterPresentation?.active) {
        onComposerSubmit?.({ text, submitMethod, ...storyActionIds(story), storyEnding: true });
        composerInputRef.current?.focus({ preventScroll: true });
        return;
      }
      onComposerSubmit?.({
        text, submitMethod,
        ...(activeStory ? storyActionIds(activeStory) : {}),
      });
      if (catLocalTextOnly) {
        setCatDraft('');
      } else {
        setDraft('');
      }
    } finally {
      requestAnimationFrame(() => { submittingRef.current = false; });
    }
  }

  const translateButtonNode = (
    <button
      className={`composer-tool-btn composer-tool-btn--translate composer-translate-btn${translateEnabled ? ' is-active' : ''}`}
      type="button"
      aria-label={resolvedTranslateAriaLabel}
      aria-pressed={translateEnabled}
      data-neko-tooltip={translateButtonLabel}
      disabled={composerInteractionsDisabled || !!practice}
      onClick={() => onTranslateToggle?.()}
    >
      {/* 开着时钮写的是 is-active，样式库认不到：图标自己收成单色 */}
      <NekoIcon name="translate" entry className={`composer-tool-icon${translateEnabled ? ' nk-icon--deep' : ''}`} />
    </button>
  );

  const jukeboxButtonNode = (
    <button
      className="composer-tool-btn composer-tool-btn--music"
      type="button"
      aria-label={jukeboxButtonAriaLabel}
      data-neko-tooltip={jukeboxButtonLabel}
      disabled={composerInteractionsDisabled || !!practice}
      onClick={() => onJukeboxClick?.()}
    >
      <NekoIcon name="music" entry className="composer-tool-icon" />
    </button>
  );

  const galgameToggleButtonNode = (
    <button
      className={`composer-tool-btn composer-tool-btn--choices composer-galgame-btn${galgameModeEnabled ? ' is-active' : ''}`}
      type="button"
      aria-label={resolvedGalgameAriaLabel}
      aria-pressed={galgameModeEnabled}
      data-neko-tooltip={galgameToggleButtonLabel}
      disabled={composerInteractionsDisabled}
      onClick={() => onGalgameModeToggle?.()}
    >
      <NekoIcon name="choices" entry className={`composer-tool-icon${galgameModeEnabled ? ' nk-icon--deep' : ''}`} />
    </button>
  );

  const menuItems = practice ? toolIconItems.filter(item => practice.handles.includes(item.id)) : configuredToolIconItems;
  const emojiToolMenuNode = (
    <div className="composer-tool-menu" ref={toolMenuRef}>
      <button
        className={`composer-tool-btn composer-tool-btn--props composer-emoji-btn${toolMenuOpen || activeToolItem ? ' is-active' : ''}`}
        type="button"
        aria-label={selectedEmojiButtonAriaLabel}
        data-neko-tooltip={selectedEmojiButtonAriaLabel}
        aria-controls={toolMenuOpen ? 'composer-tool-popover' : undefined}
        aria-expanded={toolMenuOpen}
        disabled={composerInteractionsDisabled}
        onClick={() => {
          if (practice) return practice.tool ? practice.activate(practice.tool) : practice.toggle();
          if (activeToolItem) {
            clearAvatarTool();
            return;
          }
          setToolMenuOpen(open => !open);
        }}
      >
        {activeToolItem && activeToolMenuVisual?.imagePath ? (
          // 选中了某个道具：钮上显示道具本身的图（不是图标）
          <img
            className="composer-tool-btn-image"
            src={activeToolMenuVisual.imagePath}
            style={{
              transform: `translate(${activeToolMenuVisual.offsetX ?? 0}px, ${activeToolMenuVisual.offsetY ?? 0}px) scale(${activeToolItem.menuIconScale ?? 1})`,
            }}
            alt=""
            aria-hidden="true"
          />
        ) : (
          <NekoIcon name="props" entry className={`composer-tool-icon${toolMenuOpen || activeToolItem ? ' nk-icon--deep' : ''}`} />
        )}
      </button>
      {activeToolItem ? (
        <button
          className="composer-tool-clear-btn"
          type="button"
          aria-label={clearAvatarToolAriaLabel}
          data-neko-tooltip={clearAvatarToolAriaLabel}
          disabled={composerInteractionsDisabled}
          onClick={(event) => {
            event.stopPropagation();
            if (practice?.tool) return practice.activate(practice.tool);
            clearAvatarTool();
          }}
        >
          <NekoIcon name="x" className="composer-tool-clear-icon" />
        </button>
      ) : null}
      {toolMenuOpen ? (
        <div
          id="composer-tool-popover"
          className="composer-icon-popover"
          role="group"
          aria-label={toolIconsAriaLabel}
          data-avatar-tool-button-count={menuItems.length + (practice ? 0 : 1)}
        >
          {menuItems.map(item => {
            const itemLabel = getToolItemLabel(item);
            const menuVariant = activeAvatarToolId === item.id
              ? effectiveToolVariant
              : 'primary';
            const menuVisual = resolveAvatarToolMenuIconVisual(item, menuVariant);
            return (
              <button
                key={item.id}
                className={`composer-icon-button${activeAvatarToolId === item.id ? ' is-active' : ''}`}
                type="button"
                data-avatar-tool-id={item.id}
                aria-pressed={activeAvatarToolId === item.id}
                aria-label={itemLabel}
                data-neko-tooltip={itemLabel}
                disabled={composerInteractionsDisabled}
                onClick={(event) => {
                  if (practice) return practice.activate(item.id);
                  selectAvatarTool(item, event);
                  setToolMenuOpen(false);
                }}
              >
                <img
                  className="composer-icon-button-image"
                  src={menuVisual.imagePath}
                  style={{
                    transform: `translate(${menuVisual.offsetX}px, ${menuVisual.offsetY}px) scale(${item.menuIconScale ?? 1})`,
                  }}
                  alt=""
                  aria-hidden="true"
                />
              </button>
            );
          })}
          {!practice ? <button
            className="composer-icon-button full-avatar-tool-settings-button"
            type="button"
            aria-label={i18n('chat.avatarToolEdit', 'Edit quick tools')}
            data-neko-tooltip={i18n('chat.avatarToolEdit', 'Edit quick tools')}
            disabled={composerInteractionsDisabled}
            onClick={(event) => {
              const rect = event.currentTarget.getBoundingClientRect();
              setAvatarToolManagerAnchorRect({
                left: rect.left,
                top: rect.top,
                right: rect.right,
                bottom: rect.bottom,
                width: rect.width,
                height: rect.height,
              });
              setAvatarToolManagerOpen(true);
            }}
          >
            <NekoIcon name="edit" className="full-avatar-tool-settings-icon" />
          </button> : null}
        </div>
      ) : null}
    </div>
  );

  const choiceLayerNode = (
    <div
      className="composer-choice-layer"
      data-choice-layer-open={choiceLayerOpen ? 'true' : 'false'}
      data-chat-surface-mode={chatSurfaceMode}
    >
      {afterIdeas}
      {galgameOptionsVisible ? (
        <div
          className={`composer-galgame-slot${choiceLayerOpen && galgameOptionsVisible ? ' is-open' : ''}`}
          data-neko-capture-mask="choices"
          aria-hidden={!(choiceLayerOpen && galgameOptionsVisible)}
        >
          <div
            className={`composer-galgame-options${galgameOptionsLoading ? ' is-loading' : ''}`}
            role="group"
            aria-label={galgameToggleButtonLabel}
          >
            {galgameOptions.length > 0
              ? galgameOptions.slice(0, 3).map((option, index) => (
                  <button
                    key={`${index}-${option.label}`}
                    type="button"
                    className="composer-galgame-option"
                    disabled={composerInteractionsDisabled || galgameOptionsLoading}
                    tabIndex={choiceLayerOpen && galgameOptionsVisible ? 0 : -1}
                    onClick={() => {
                      if (practice) return practice.activateChoice(option);
                      if (submittingRef.current) return;
                      submittingRef.current = true;
                      try {
                        onGalgameOptionSelect?.(option);
                      } finally {
                        requestAnimationFrame(() => { submittingRef.current = false; });
                      }
                    }}
                  >
                    <span className="composer-galgame-option-label" aria-hidden="true">{option.label}.</span>
                    <span className="composer-galgame-option-text">{option.text}</span>
                  </button>
                ))
              : galgameOptionsLoading
                ? ['A', 'B', 'C'].map((label) => (
                    <button
                      key={label}
                      type="button"
                      className="composer-galgame-option is-placeholder"
                      disabled
                      tabIndex={-1}
                    >
                      <span className="composer-galgame-option-label" aria-hidden="true">{label}.</span>
                      <span className="composer-galgame-option-text">{galgameLoadingLabel}</span>
                    </button>
                  ))
                : null}
          </div>
        </div>
      ) : null}
      {choicePromptHasOptions && (!story || !!storySlot) && choicePrompt.source !== 'mini_game_invite' ? (
        <div
          className={`composer-galgame-slot composer-choice-slot${choiceLayerOpen ? ' is-open' : ''} is-${choicePrompt.source}`}
          data-neko-capture-mask="choices"
          aria-hidden={choiceLayerOpen ? 'false' : 'true'}
          data-choice-source={choicePrompt.source}
          {...storySlot}
        >
          <div
            className="composer-galgame-options composer-choice-options"
            role="group"
            aria-label={choicePrompt.source === 'new_user_icebreaker'
              ? i18n('chat.newUserIcebreakerOptionsAriaLabel', 'New user icebreaker options')
              : galgameToggleButtonLabel}
          >
            {choicePrompt.options.slice(0, 3).map((option, index) => (
              <button
                key={`${index}-${option.choice}`}
                type="button"
                className="composer-galgame-option composer-choice-option"
                data-yui15-reply={storySlot ? index : undefined}
                onMouseDown={storySlot ? event => event.preventDefault() : undefined}
                disabled={composerInteractionsDisabled}
                onClick={() => {
                  if (activeStory) return selectStory(option);
                  if (submittingRef.current) return;
                  submittingRef.current = true;
                  try {
                    onChoiceSelect?.(option, choicePrompt.source);
                  } finally {
                    requestAnimationFrame(() => { submittingRef.current = false; });
                  }
                }}
              >
                <span className="composer-galgame-option-text composer-choice-option-text">
                  {option.label}
                </span>
              </button>
            ))}
            {seatReply && <SeatReplyHint copy={seatReply} onWrite={() => composerInputRef.current?.focus()} />}
          </div>
        </div>
      ) : null}
    </div>
  );

  // Answered invitations whose prompt the host has cleared; each one stays as a
  // one-line trace right after the message the card followed.
  const visibleInviteResolutions = inviteResolutions.filter(item => item.sessionId !== activeInvitePrompt?.sessionId);
  const inviteResolutionsByAnchor = new Map<string, typeof visibleInviteResolutions>();
  for (const item of visibleInviteResolutions) {
    const bucket = inviteResolutionsByAnchor.get(item.anchorMessageId) || [];
    bucket.push(item);
    inviteResolutionsByAnchor.set(item.anchorMessageId, bucket);
  }
  // These opening lines were delivered on stage, so startStory deliberately
  // does not append them again. Use a transient ordinary bubble only until
  // the first reply. Neither history nor the real-time speaker sees a replay.
  const opening = activeStory?.story;
  const stagedLine = opening?.node === 'root' && (opening.turn ?? 1) === 1 &&
    !opening.ending && (opening.day === 13 || opening.day === 15) ? opening.line : '';
  const latest = messages[messages.length - 1];
  const showStagedLine = stagedLine && !(latest?.role === 'assistant' &&
    latest.blocks.some(block => block.type === 'text' && block.text === stagedLine));
  const stagedMessage: ChatMessage | null = showStagedLine && activeStory ? {
    id: activeStory.sessionId + ':opening', role: 'assistant', author: assistantName || title,
    time: '', avatarUrl: openingAvatar(), blocks: [{ type: 'text', text: stagedLine }],
  } : null;
  const messageListNode = (
    <MessageList
      key={practice ? 'practice' : 'ordinary'}
      practice={!!practice}
      messages={messages}
      ariaLabel={messageListAriaLabel}
      failedStatusLabel={failedStatusLabel}
      thinking={focusThinking}
      onAction={onMessageAction}
      renderAfterMessage={inviteResolutionsByAnchor.size > 0 ? (message) => (
        inviteResolutionsByAnchor.get(message.id)?.map(item => (
          <MiniGameInviteResolutionRow key={`invite-resolution-${item.sessionId}`} resolution={item} />
        ))
      ) : undefined}
      footerKey={activeInvitePrompt ? activeInvitePrompt.sessionId || 'mini-game-invite' : stagedMessage?.id}
      footer={activeInvitePrompt ? (
        <MiniGameInviteRow key={activeInvitePrompt.sessionId}>
          <MiniGameInvitePrompt prompt={activeInvitePrompt} presentation="card"
            disabled={composerInteractionsDisabled} onSelect={(option) => {
              if (submittingRef.current) return;
              submittingRef.current = true;
              try {
                recordInviteResolution({ prompt: activeInvitePrompt, option, messages, settled: false });
                onChoiceSelect?.(option, 'mini_game_invite');
              } finally {
                requestAnimationFrame(() => { submittingRef.current = false; });
              }
            }} />
        </MiniGameInviteRow>
      ) : stagedMessage ? <MessageBubble message={stagedMessage} /> : null}
    />
  );

  return (
    <main
      className={`app-shell ${surfaceModeClassName}`}
      ref={appShellRef}
      data-yui15-step={practice?.s.step.stepId}
      data-chat-surface-mode={chatSurfaceMode}
      data-focus-active={focusActive ? 'true' : 'false'}
    >
      {focusActive ? (
        <div
          className="chat-surface-focus-indicator"
          role="status"
          aria-live="polite"
          data-neko-tooltip={i18n('chat.focusIndicator', '凝神中')}
        >
          <span className="chat-surface-focus-indicator-label">
            {i18n('chat.focusIndicator', '凝神中')}
          </span>
        </div>
      ) : null}
      <div className="chat-focus-overlay" aria-hidden="true" />
      <AvatarToolVisuals model={avatarToolRuntime.visualModel} />
      <AvatarToolItemManager
        open={!practice && !composerHidden && !catLocalTextOnly && avatarToolManagerOpen}
        activeToolIds={activeAvatarToolIds}
        availableTools={localAvatarToolCatalog.items}
        runnableToolIds={localAvatarToolCatalog.registry.validIds}
        anchorRect={avatarToolManagerAnchorRect}
        onSave={handleAvatarToolManagerSave}
        onCancel={() => {
          setAvatarToolManagerOpen(false);
          setAvatarToolManagerAnchorRect(null);
        }}
        createLimits={localAvatarToolCatalog.limits}
        userName={userName}
        assistantName={assistantName}
        onCreate={localAvatarToolCatalog.create}
        onLoadDetail={localAvatarToolCatalog.detail}
        onUpdate={localAvatarToolCatalog.update}
        onDelete={deleteLocalTool}
        catalogAuthoritativeLoaded={localAvatarToolCatalog.authoritativeLoaded}
        catalogRefreshFailed={localAvatarToolCatalog.refreshFailed}
        onExternalEditorResult={handleAvatarToolEditorResult}
      />
      <section
        className={`chat-window ${surfaceModeClassName}`}
        aria-label={chatWindowAriaLabel}
        data-chat-surface-mode={chatSurfaceMode}
      >
        <header className="window-topbar">
          <div className="window-title-group">
            <div className="window-avatar window-avatar-image-shell">
              <img className="window-avatar-image" src={iconSrc} alt={title} />
            </div>
            <h1 className="window-title" id="react-chat-window-title">{title}</h1>
          </div>
          {/* Avatar button moved to #react-chat-window-header-actions in host template */}
        </header>

        <section className="chat-body">
          <div className="chat-clear-screen-tools full-chat-clear-screen-tools">
            {!practice && !catLocalTextOnly && theaterPresentation?.active !== true ? <LifeSurface messages={messages} /> : null}
            {!practice && theaterPresentation?.active !== true ? <ClearChatScreenButton /> : null}
          </div>
          {practice?.s.controls ? (
            <ExportHistoryPanel {...practicePanel(practice)} messages={messages}
              choiceLayerAbove={false} failedStatusLabel={failedStatusLabel} />
          ) : messageListNode}
        </section>

        {!composerHidden ? (
        <footer
          className={`composer-panel ${surfaceModeClassName}${galgameModeEnabled ? ' is-galgame-mode' : ''}`}
          data-chat-surface-mode={chatSurfaceMode}
        >
          <div id="music-player-mount" />
          {/* 串门工具条（full 自己的一份，与 compact 不共用代码）：宿主给状态与按钮，点按钮回传 id */}
          {!catLocalTextOnly && theaterPresentation?.active !== true && visitBar && (visitBar.badge || visitBar.actions.length > 0) ? (
            <div
              className={`full-visit-bar is-${visitBar.tone ?? 'idle'}`}
              role="toolbar"
              aria-label={i18n('chat.visitBarAriaLabel', 'Visit')}
            >
              {visitBar.badge ? <span className="full-visit-bar-badge">{visitBar.badge}</span> : null}
              {visitBar.detail ? <span className="full-visit-bar-detail">{visitBar.detail}</span> : null}
              {visitBar.actions.map((action) => (
                <button
                  key={action.id}
                  type="button"
                  className={`full-visit-bar-action is-${action.variant ?? 'secondary'}`}
                  disabled={action.disabled}
                  aria-pressed={typeof action.pressed === 'boolean' ? action.pressed : undefined}
                  data-visit-bar-action={action.id}
                  onClick={() => onVisitBarAction?.(action.id)}
                >
                  {action.label}
                </button>
              ))}
            </div>
          ) : null}
          {!catLocalTextOnly && composerAttachments.length > 0 ? (
            <div className="composer-attachments" aria-label={composerAttachmentsAriaLabel}>
              {composerAttachments.map((attachment) => (
                <figure key={attachment.id} className="composer-attachment-card">
                  <img
                    className="composer-attachment-image"
                    src={attachment.url}
                    alt={attachment.alt || ''}
                    loading="lazy"
                  />
                  <button
                    className="composer-attachment-remove"
                    type="button"
                    aria-label={`${removeAttachmentButtonAriaLabel}: ${attachment.alt || attachment.id}`}
                    aria-disabled={composerInteractionsDisabled}
                    disabled={composerInteractionsDisabled}
                    onClick={() => {
                      if (!composerInteractionsDisabled) {
                        onComposerRemoveAttachment?.(attachment.id);
                      }
                    }}
                  >
                    <NekoIcon name="x" className="composer-attachment-remove-icon" />
                  </button>
                </figure>
              ))}
            </div>
          ) : null}
          <form className="composer" onSubmit={(event) => {
            event.preventDefault();
            submitDraft('button');
          }}>
            <div className="composer-input-shell">
              <textarea
                key={practice ? 'practice' : 'ordinary'}
                ref={composerInputRef}
                className="composer-input"
                placeholder={seatReply?.placeholder ?? inputPlaceholder}
                aria-label={seatReply?.placeholder ?? inputPlaceholder}
                rows={1}
                value={visibleDraft}
                readOnly={composerInteractionsDisabled || !!practice && !practice.canType}
                disabled={composerInteractionsDisabled}
                onChange={(event) => {
                  if (practice) return practice.setDraft(event.target.value);
                  if (catLocalTextOnly) {
                    setCatDraft(event.target.value);
                  } else {
                    setDraft(event.target.value);
                  }
                }}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing) return;
                  if (event.key === 'Enter' && !event.shiftKey) {
                    event.preventDefault();
                    submitDraft('enter');
                  }
                }}
              />
              {!catLocalTextOnly ? choiceLayerNode : null}
              <div
                className="composer-bottom-bar"
                ref={handleComposerBottomBarRef}
              >
                {!catLocalTextOnly ? <div className="composer-bottom-tools" aria-label={composerToolsAriaLabel}>
                  <button
                    className="composer-tool-btn composer-tool-btn--image"
                    type="button"
                    aria-label={resolvedImportImageAriaLabel}
                    data-neko-tooltip={importImageButtonLabel}
                    disabled={composerInteractionsDisabled || !!practice}
                    onClick={() => onComposerImportImage?.()}
                  >
                    <NekoIcon name="image-add" entry className="composer-tool-icon" />
                  </button>
                  <span className="composer-tool-divider" aria-hidden="true">|</span>
                  <button
                    className="composer-tool-btn composer-tool-btn--screenshot"
                    type="button"
                    aria-label={resolvedScreenshotAriaLabel}
                    data-neko-tooltip={screenshotButtonLabel}
                    disabled={composerInteractionsDisabled || !!practice}
                    onClick={() => onComposerScreenshot?.()}
                  >
                    <NekoIcon name="screenshot" entry className="composer-tool-icon" />
                  </button>
                  {/* 这条分隔符在 expanded / compact 两态下都常驻同一位置，避免切换时闪烁 */}
                  <span className="composer-tool-divider" aria-hidden="true">|</span>
                  {showRightTools ? (
                    <div
                      ref={composerToolsRightRef}
                      className={`composer-tools-right${composerLayout === 'collapsing' ? ' is-leaving' : ''}`}
                      key="composer-tools-expanded"
                      style={
                        composerLayout === 'collapsing' && collapseFromWidth != null
                          ? ({ '--collapse-from-width': `${collapseFromWidth}px` } as CSSProperties)
                          : undefined
                      }
                    >
                      {galgameToggleButtonNode}
                      <span className="composer-tool-divider" aria-hidden="true">|</span>
                      {translateButtonNode}
                      <span className="composer-tool-divider" aria-hidden="true">|</span>
                      {jukeboxButtonNode}
                      <span className="composer-tool-divider" aria-hidden="true">|</span>
                      {emojiToolMenuNode}
                    </div>
                  ) : (
                    <div
                      className={`composer-overflow-menu${composerLayout === 'expanding' ? ' is-leaving' : ''}`}
                      key="composer-tools-collapsed"
                      ref={overflowMenuRef}
                    >
                      <button
                        className={`composer-tool-btn composer-overflow-btn${overflowMenuOpen ? ' is-active' : ''}`}
                        type="button"
                        aria-label={overflowMenuAriaLabel}
                        data-neko-tooltip={overflowMenuAriaLabel}
                        aria-haspopup="true"
                        aria-expanded={overflowMenuOpen}
                        disabled={composerInteractionsDisabled}
                        onClick={() => setOverflowMenuOpen(open => !open)}
                      >
                        <NekoIcon name="more" className="composer-tool-icon" />
                      </button>
                      {overflowMenuOpen ? (
                        <div
                          className="composer-overflow-popover"
                          role="group"
                          aria-label={overflowMenuAriaLabel}
                        >
                          {galgameToggleButtonNode}
                          {translateButtonNode}
                          {jukeboxButtonNode}
                          {emojiToolMenuNode}
                        </div>
                      ) : null}
                    </div>
                  )}
                </div> : null}
                <div className="composer-send-actions">
                  {audioMessageControl}
                  {!audioMessageActive ? (
                    <button className="send-button-circle" type="submit" aria-label={sendButtonLabel} disabled={!canSubmit}>
                      {/* 肉垫：样式库的 --nk-paw-mask 画在 ::before 上，钮里不放图片 */}
                      <span className="send-button-paw" aria-hidden="true" />
                    </button>
                  ) : null}
                </div>
              </div>
            </div>
          </form>
        </footer>
        ) : null}
      </section>
    </main>
  );
}
