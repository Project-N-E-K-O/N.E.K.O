import { ChatScreenVisibilityProvider, useChatScreenVisibility } from './ChatScreenVisibility';
import {
  useState,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useCallback,
  type CSSProperties,
  type FocusEvent as ReactFocusEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type WheelEvent as ReactWheelEvent,
} from 'react';
import { createPortal } from 'react-dom';
import { useReplyTailPresentation } from './useReplyTailPresentation';
import { CompactAskOrRecommendationPrompt, NekoPowerAskWaitingReport } from './CompactNekoPowerAskPrompt';
import { useNekoPowerAskDrafts } from './NekoPowerAskBlock';
import ScreenObservationExposure from './ScreenObservationExposure';
import MiniGameInvitePrompt from './MiniGameInvitePrompt';
import { useMiniGameInviteResolutionRecorder } from './miniGameInviteResolutions';
import AvatarToolItemManager, {
  type AvatarToolEditorResultMessage,
  type AvatarToolManagerAnchorRect,
} from './AvatarToolItemManager';
import AvatarToolQuickbar from './AvatarToolQuickbar';
import FullChatSurface from './FullChatSurface';
import AudioMessageComposer, { useAudioMessageComposer } from './AudioMessageComposer';
import NekoTooltipLayer from './NekoTooltipLayer';
import AvatarToolVisuals from './avatar-tools/presentation';
import { useAvatarToolRuntime } from './avatar-tools/runtime';
import { useLocalAvatarToolCatalog } from './avatar-tools/useLocalAvatarToolCatalog';
import { useAvatarToolSurfaceSlots } from './avatar-tools/useAvatarToolSurfaceSlots';
import { useFocusGlow } from './useFocusGlow';
import { useGuideChatButtonLock } from './useGuideChatButtonLock';
import { claimOrdinaryDraftRestore } from './theaterDraftRestore';
import { isPointInCompactInputPill, isPointInCompactToolRowHoverRegion } from './compactToolHoverGeometry';
import CompactExportHistoryPanel, {
  COMPACT_EXPORT_SELECTION_LIMIT,
  isCompactExportMessageSelectable,
  type CompactExportActionRequest,
  type CompactExportPreviewResult,
} from './CompactExportHistoryPanel';
import { getChatCompanionEmptyStateFallback, getChatEmptyStateFallback } from './chat-copy';
import { i18n } from './i18n';
import {
  type ChatMessage,
  type MessageAction,
  type ChatWindowSchemaProps,
  type ComposerSubmitPayload,
  type ComposerAttachment,
  type AvatarInteractionPayload,
  type AvatarToolStatePayload,
  type CompactChatState,
  type GalgameOption,
  type ChoiceOption,
  type ChoicePromptSource,
  type TheaterPresentation,
} from './message-schema';
import {
  getAvatarToolItemLabel,
  type AvatarToolId,
  type AvatarToolItem,
} from './avatarTools';

export {
  COMPACT_TOOL_WHEEL_DETENT_SOUND_SRCS,
  COMPACT_TOOL_WHEEL_REBOUND_SOUND_SRC,
  getCompactToolWheelReboundVisualIntensity,
  getCompactToolWheelReboundVolume,
  preloadCompactToolWheelSounds,
  playCompactToolWheelDetentSound,
  playCompactToolWheelReboundSound,
  resetCompactToolWheelDetentAudioForTests,
} from './compactToolWheelAudio';

export type ChatWindowProps = ChatWindowSchemaProps & {
  audioMessageControl?: import('react').ReactNode;
  audioMessageActive?: boolean;
  onMessageAction?: (message: ChatMessage, action: MessageAction) => void;
  onComposerImportImage?: () => void;
  onComposerScreenshot?: () => void;
  onComposerRemoveAttachment?: (attachmentId: ComposerAttachment['id']) => void;
  onComposerSubmit?: (payload: ComposerSubmitPayload) => void;
  onTheaterSubmit?: (text: string) => void;
  onAvatarInteraction?: (payload: AvatarInteractionPayload) => void;
  onAvatarToolStateChange?: (payload: AvatarToolStatePayload) => void;
  onJukeboxClick?: () => void;
  onExportConversationClick?: () => void;
  onTranslateToggle?: () => void;
  onGalgameModeToggle?: () => void;
  onGalgameOptionSelect?: (option: GalgameOption) => void;
  onTheaterSuggestedInputSelect?: (text: string) => void;
  onTheaterEnd?: () => void;
  // ChoicePrompt remains part of ChatWindowSchemaProps. Keep the legacy galgame
  // callback path until the host fully migrates to the shared choice slot.
  onChoiceSelect?: (option: ChoiceOption, source: ChoicePromptSource) => void;
  onVisitBarAction?: (actionId: string) => void;
  onCompactChatStateChange?: (state: CompactChatState) => void;
  onCompactMinimizeRequest?: () => void;
  // 注：compactMinimizeCancelSeq 在 message-schema.ts 的 chatWindowPropsSchema 里声明
  // （ChatWindowSchemaProps 已含），必须在 schema 里、否则 parse 会 strip 掉（Codex P2）。
};

type CompactInlineExportBridge = {
  buildCompactInlinePreview?: (request: CompactExportActionRequest) => Promise<CompactExportPreviewResult> | CompactExportPreviewResult;
  copyCompactInlineSelection?: (request: CompactExportActionRequest) => Promise<void> | void;
  downloadCompactInlineSelection?: (request: CompactExportActionRequest) => Promise<void> | void;
};

const defaultMessages: ChatMessage[] = [];

function hasSingleInsertedLineBreak(previousValue: string, currentValue: string): boolean {
  if (currentValue.length !== previousValue.length + 1) return false;

  for (let index = 0; index < currentValue.length; index += 1) {
    if (currentValue[index] !== '\n') continue;
    if (currentValue.slice(0, index) + currentValue.slice(index + 1) === previousValue) {
      return true;
    }
  }

  return false;
}

function getEffectiveCompactChatState(
  requestedState: CompactChatState,
  hasVisibleChoices: boolean,
  composerHidden: boolean,
): CompactChatState {
  if (composerHidden) {
    return 'default';
  }
  if (requestedState === 'input') {
    return 'input';
  }
  if (hasVisibleChoices) {
    return 'options';
  }
  if (requestedState === 'options') {
    return 'default';
  }
  return requestedState;
}

const COMPACT_SPEECH_REVEAL_MAX_CHARS_PER_SECOND = 8;
const COMPACT_SPEECH_TURN_MERGE_WINDOW_MS = 12000;
const COMPACT_SPEECH_FALLBACK_REVEAL_DELAY_MS = 700;
const SPEECH_PLAYBACK_STATE_STORAGE_KEY = 'neko_speech_playback_state';
const SPEECH_PLAYBACK_CHANNEL_NAME = 'neko_speech_playback_channel';
const COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY = 'neko.reactChatWindow.compactExportHistoryOpen';
// ⚠️ 'neko.experiment.compactHistoryDefault' 是已退役的「历史首启默认」A/B 分组 key（退役记录见
// utils/token_tracker.py 的已退役实验清单）：存量用户 localStorage 里仍残留 'open'/'closed' 值，
// 只停读写、不清理（保留取证窗口），勿把该 key 名挪作他用。
const COMPACT_HISTORY_HEIGHT_STORAGE_KEY = 'neko.reactChatWindow.compactHistorySlotHeight';
export const COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS = 560;
const COMPACT_INPUT_TOOL_TOGGLE_HOVER_OUTSET = 14;
const COMPACT_TOOL_ROW_LAYOUT_WAIT_MS = 400;
// Keep surface dragging on the toggle, input frame, and yarn ball.
const COMPACT_INPUT_TOOL_ORIGIN_DRAG_THRESHOLD = 6;
const COMPACT_SURFACE_RESIZE_MIN_WIDTH = 180;
// compact 对话条默认/初始宽度（无法从 rect/CSS 量到时的回退值）。与 resize 下限解耦：
// 减小最短宽度只动 RESIZE_MIN_WIDTH，默认仍是这个值，保证「默认宽度不变」。
const COMPACT_SURFACE_DEFAULT_WIDTH = 430;
const COMPACT_SURFACE_RESIZE_MOBILE_MIN_WIDTH = 180;
const COMPACT_SURFACE_RESIZE_MAX_WIDTH = 720;
const COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER = 32;
const COMPACT_SURFACE_RESIZE_MOBILE_VIEWPORT_GUTTER = 16;
// compact 历史堆砌区（CompactExportHistoryPanel）顶部 resize bar 的高度上限钳位参数。
// 下限压到 ~1-2 个气泡以便节约屏幕；上限对齐 anchor 的 max-height（width*1.46 / 78% 视口），
// 避免拖超 anchor 二次截断产生「拖了没反应」的死区。默认（未拖动）公式仍是 width*1.18 / 63%。
const COMPACT_HISTORY_SLOT_MIN_HEIGHT = 120;
const COMPACT_HISTORY_SLOT_MAX_VIEWPORT_RATIO = 0.78;
const COMPACT_HISTORY_SLOT_DEFAULT_WIDTH_RATIO = 1.18;
const COMPACT_HISTORY_SLOT_DEFAULT_VIEWPORT_RATIO = 0.63;
// scroll 区上方的 bar(12px+margin) 与下方 controls(展开块 ≤44px) 的固定 chrome；
// 从 anchor max-height 里扣掉，避免拖到上限时 scroll 吃满 anchor、controls 溢出被裁成非交互。
const COMPACT_HISTORY_SLOT_CHROME_RESERVE = 72;
const COMPOSER_OPTION_MARQUEE_MIN_DISTANCE = 6;
const COMPOSER_OPTION_MARQUEE_MIN_DURATION_MS = 1400;
const COMPOSER_OPTION_MARQUEE_MAX_DURATION_MS = 12000;
const COMPOSER_OPTION_MARQUEE_PIXELS_PER_SECOND = 96;
const COMPOSER_OPTION_MARQUEE_END_PADDING = 28;

type CompactSurfaceResizeSide = 'left' | 'right';

type CompactSurfaceResizeState = {
  pointerId: number;
  side: CompactSurfaceResizeSide;
  startPointerX: number;
  startWidth: number;
  lastWidth: number;
  limitStalled: boolean;
  anchorLeftScreen: number;
  anchorRightScreen: number;
  anchorTopScreen: number;
  surfaceHeight: number;
  captureTarget: Element | null;
};

type CompactHistoryResizeState = {
  pointerId: number;
  startPointerY: number;
  startHeight: number;
  initialHeight: number;
  lastHeight: number;
  startedSlotHeight: number | null;
  heightChanged: boolean;
  limitStalled: boolean;
  captureTarget: Element | null;
};

function formatTheaterBlockText(
  type: 'player_action' | 'narration' | 'dialogue' | 'ending',
  text: string,
  displayKind?: 'action' | 'scene',
): string {
  const normalized = text.trim();
  if (type !== 'narration' || displayKind !== 'action' || !normalized) return normalized;
  // 旧记录可能已经自带括号；展示层只补一层，不能改写服务端保存的原始正文。
  const alreadyWrapped = (
    (normalized.startsWith('（') && normalized.endsWith('）'))
    || (normalized.startsWith('(') && normalized.endsWith(')'))
  );
  return alreadyWrapped ? normalized : `（${normalized}）`;
}

type CompactMessagePreview = {
  messageId: string;
  // Stable identity of the whole merged turn: the id of the earliest message
  // folded into this preview. Unchanged as more bubbles stream into the same
  // turn (messageId re-keys to the latest bubble, this does not), and changes
  // when a genuinely new turn begins. Used to tell an appended bubble from a
  // new turn without relying on text-prefix matching.
  turnStartId: string;
  turnId?: string;
  author: string;
  text: string;
  fullText: string;
  isStreaming: boolean;
  isAssistant: boolean;
  isGuide: boolean;
};

type CompactCaptionState = {
  turnId: string;
  segmentId: string;
  lastSegmentText: string;
  segments: Array<{
    segmentId: string;
    text: string;
  }>;
  text: string;
  isEnded?: boolean;
};

type DesktopCompactChoicePlacementLayout = {
  compactToolLayout?: 'row' | null;
  compactChoicePlacement?: 'above' | 'below' | null;
  surface?: {
    left?: number;
    top?: number;
    width?: number;
    height?: number;
  } | null;
  windowBounds?: {
    x?: number;
    y?: number;
    width?: number;
    height?: number;
  } | null;
  workArea?: {
    x?: number;
    y?: number;
    width?: number;
    height?: number;
  } | null;
};

function clampCompactSurfaceResizeWidth(
  width: number,
  maxAvailableWidth: number,
  minAvailableWidth = COMPACT_SURFACE_RESIZE_MIN_WIDTH,
  viewportGutter = COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER,
): number {
  const maxWidth = Math.max(
    0,
    Math.min(COMPACT_SURFACE_RESIZE_MAX_WIDTH, maxAvailableWidth - viewportGutter),
  );
  const minWidth = Math.min(minAvailableWidth, maxWidth || minAvailableWidth);
  return Math.round(Math.max(minWidth, Math.min(width, Math.max(minWidth, maxWidth))));
}

function getCompactSurfaceResizePointerX(event: ReactPointerEvent<HTMLDivElement>): number {
  const screenX = Number(event.screenX);
  if (Number.isFinite(screenX)) {
    return screenX;
  }
  return event.clientX;
}

function isDesktopCompactSurfaceLayoutActive(): boolean {
  return typeof window !== 'undefined'
    && !!(window as typeof window & {
      __nekoDesktopCompactLayout?: { windowBounds?: unknown } | null;
    }).__nekoDesktopCompactLayout?.windowBounds;
}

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

function readPersistedCompactHistorySlotHeight(): number | null {
  if (typeof window === 'undefined') return null;
  try {
    const persisted = window.localStorage?.getItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY);
    if (persisted === null || persisted === undefined) return null;
    const value = Number(persisted);
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

function persistCompactHistorySlotHeight(value: number | null) {
  if (typeof window === 'undefined') return;
  try {
    if (value === null) {
      window.localStorage?.removeItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY);
    } else {
      window.localStorage?.setItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY, String(Math.round(value)));
    }
  } catch {
    // localStorage can be unavailable in restricted hosts; keep the in-memory state.
  }
}

// 历史区高度上限的基数：Electron 独立窗口用工作区高度（窗口可能只覆盖部分屏，不能用 innerHeight），
// 网页路径用视口高度。与 styles.css 里默认公式的 63vh / workarea*0.63 取同一基数。
function getCompactHistoryViewportBase(): number {
  if (typeof window === 'undefined') return 900;
  const desktopLayout = (window as typeof window & {
    __nekoDesktopCompactLayout?: { workArea?: { height?: number } | null } | null;
  }).__nekoDesktopCompactLayout;
  const workAreaHeight = Number(desktopLayout?.workArea?.height);
  if (isDesktopCompactSurfaceLayoutActive() && Number.isFinite(workAreaHeight) && workAreaHeight > 0) {
    return workAreaHeight;
  }
  return window.innerHeight || 900;
}

function getCompactHistoryResizePointerY(event: ReactPointerEvent<HTMLDivElement>): number {
  const screenY = Number(event.screenY);
  if (Number.isFinite(screenY)) {
    return screenY;
  }
  return event.clientY;
}

type SpeechPlaybackState = {
  active: boolean;
  turnId?: string | null;
  playbackTurnId?: string | null;
  speechId?: string | null;
  audioContextTime: number;
  playbackStartAudioTime: number;
  playbackEndAudioTime: number;
  updatedAt: number;
};

function normalizeCompactPreviewText(text: string): string {
  return text
    .replace(/\[play_music:[^\]]*(\]|$)/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function splitCompactPreviewGraphemes(text: string): string[] {
  const segmenter = (Intl as typeof Intl & {
    Segmenter?: new (
      locale?: string,
      options?: { granularity?: 'grapheme' },
    ) => { segment(input: string): Iterable<{ segment: string }> };
  }).Segmenter;
  if (typeof segmenter === 'function') {
    return Array.from(new segmenter(undefined, { granularity: 'grapheme' }).segment(text), part => part.segment);
  }
  return Array.from(text);
}

function getCompactSpeechRevealDuration(textLength: number, audioDuration: number): number {
  const readableDuration = textLength / COMPACT_SPEECH_REVEAL_MAX_CHARS_PER_SECOND;
  return Math.max(audioDuration, readableDuration, 0.05);
}

function getEstimatedSpeechAudioTime(state: SpeechPlaybackState): number {
  if (!state.active) {
    return state.audioContextTime;
  }
  const elapsedSinceUpdate = Math.max(0, (Date.now() - state.updatedAt) / 1000);
  return state.audioContextTime + elapsedSinceUpdate;
}

function isSpeechPlaybackStateForCompactPreview(
  state: SpeechPlaybackState | null,
  preview: { turnId?: string } | null,
): state is SpeechPlaybackState {
  if (!state) return false;
  const previewTurnId = preview?.turnId;
  if (!previewTurnId) return true;
  const stateTurnIds = [state.playbackTurnId, state.turnId].filter((value): value is string => !!value);
  if (stateTurnIds.length === 0) return true;
  return stateTurnIds.includes(previewTurnId);
}

function getMessageBlockPreviewText(message: ChatMessage): string {
  if (!Array.isArray(message.blocks)) {
    return '';
  }

  const text = message.blocks.flatMap((block) => {
    switch (block.type) {
      case 'text':
      case 'status':
        return [block.text];
      case 'link':
        return [block.title || block.description || block.url];
      case 'audio_message':
        return [i18n('chat.audioHistoryMessage', 'Voice message')];
      default:
        return [];
    }
  }).join(' ');

  return normalizeCompactPreviewText(text);
}

function isGuideMessageId(id: unknown): boolean {
  return typeof id === 'string' && id.startsWith('yui-guide-');
}

function getCompactMessagePreview(messages: ChatMessage[]): CompactMessagePreview | null {
  let latestStreamingAssistantIndex = -1;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (
      message?.role === 'assistant'
      && message.status === 'streaming'
      && getMessageBlockPreviewText(message)
    ) {
      latestStreamingAssistantIndex = index;
      break;
    }
  }

  if (latestStreamingAssistantIndex >= 0) {
    const turnTexts: string[] = [];
    let turnAuthor = '';
    const latestStreamingMessage = messages[latestStreamingAssistantIndex];
    const latestStreamingTurnId = latestStreamingMessage?.turnId;
    const turnMessageId = String(latestStreamingMessage?.id || 'assistant-streaming');
    const latestStreamingIsGuide = isGuideMessageId(turnMessageId);
    // Walks backward to the earliest merged bubble, so the last assignment in
    // the loop is the turn's anchor id.
    let turnStartId = latestStreamingTurnId ? `assistant-turn:${latestStreamingTurnId}` : turnMessageId;
    let previousIncludedCreatedAt = typeof latestStreamingMessage?.createdAt === 'number'
      && Number.isFinite(latestStreamingMessage.createdAt)
      ? latestStreamingMessage.createdAt
      : null;
    for (let index = latestStreamingAssistantIndex; index >= 0; index -= 1) {
      const message = messages[index];
      if (!message) continue;
      if (message.role !== 'assistant') {
        break;
      }
      if (
        index !== latestStreamingAssistantIndex
        && (
          (latestStreamingTurnId && message.turnId !== latestStreamingTurnId)
          || latestStreamingIsGuide
          || isGuideMessageId(message.id)
        )
      ) {
        break;
      }
      if (index !== latestStreamingAssistantIndex && message.status !== 'streaming') {
        const createdAt = typeof message.createdAt === 'number' && Number.isFinite(message.createdAt)
          ? message.createdAt
          : null;
        if (!latestStreamingTurnId && (
          previousIncludedCreatedAt === null
          || createdAt === null
          || Math.abs(previousIncludedCreatedAt - createdAt) > COMPACT_SPEECH_TURN_MERGE_WINDOW_MS
        )) {
          break;
        }
        previousIncludedCreatedAt = createdAt;
      }
      // Anchor the turn to every message folded in, before the empty-text skip.
      // A bubble can be momentarily text-less (still streaming, image-only) then
      // gain text; if the anchor only moved on text-bearing bubbles it would
      // drift to a later bubble and back, re-keying the same turn as a new one
      // and replaying the caption.
      if (!latestStreamingTurnId) {
        turnStartId = String(message.id || turnMessageId);
      }
      const text = getMessageBlockPreviewText(message);
      if (!text) continue;
      turnTexts.unshift(text);
      turnAuthor = message.author || turnAuthor;
    }
    if (turnTexts.length > 0) {
      const turnText = normalizeCompactPreviewText(turnTexts.join(' '));
      return {
        messageId: turnMessageId || 'assistant-streaming',
        turnStartId,
        turnId: latestStreamingTurnId,
        author: turnAuthor,
        text: turnText,
        fullText: turnText,
        isStreaming: true,
        isAssistant: true,
        isGuide: latestStreamingIsGuide,
      };
    }
  }

  return null;
}

type ToolIconItem = AvatarToolItem;

function getToolItemLabel(item: ToolIconItem): string {
  return getAvatarToolItemLabel(item);
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

/**
 * Top-level dispatcher. The host mounts this as the chat window root. It routes
 * the `full` layout to {@link FullChatSurface} and the `compact`/`minimized`
 * layouts to {@link CompactChatApp}. The layouts stay separate while avatar-tool
 * selection, lifecycle, hit testing, feedback, payloads, and visuals use the
 * same shared runtime.
 */
export default function ChatWindowRoot(props: ChatWindowProps) {
  const audioGuideLocked = useGuideChatButtonLock();
  const target = !props.catLocalTextOnly && !props.theaterPresentation?.active ? props.audioMessageTarget : undefined;
  const send = props.onComposerAudioMessage;
  const audioComposer = useAudioMessageComposer({
    target: send ? target : undefined,
    disabled: !!props.composerDisabled || !!props.composerHidden || audioGuideLocked,
    send,
  });
  // The control stays hidden until the host provides a send path.
  const audioMessageControl = send && target ? <AudioMessageComposer composer={audioComposer} /> : null;
  const surfaceProps = { ...props, composerDisabled: !!props.composerDisabled || audioComposer.active,
    audioMessageControl, audioMessageActive: audioComposer.active,
  };
  // The host must know about a draft even while the folded compact surface
  // has unmounted the control, so it reports activity from the root hook.
  const onAudioMessageActiveChange = props.onAudioMessageActiveChange;
  useEffect(() => {
    onAudioMessageActiveChange?.(audioComposer.active, audioComposer.phase);
  }, [audioComposer.active, audioComposer.phase, onAudioMessageActiveChange]);
  useReplyTailPresentation(
    props.messages || [], false, undefined, false, '', '', true,
    props.chatSurfaceMode === 'full',
  );
  // Here, for both surfaces of the chat: what was typed into a question's card is let go of
  // with the question, whichever of them draws it.
  useNekoPowerAskDrafts(props.messages || defaultMessages);
  return (
    <ChatScreenVisibilityProvider messages={props.messages || defaultMessages}>
      {props.chatSurfaceMode === 'full'
        ? <FullChatSurface {...surfaceProps} />
        : <CompactChatApp {...surfaceProps} />}
      {/* Here too, whichever surface is drawn: the ball the chat folds into is the host's. */}
      <NekoPowerAskWaitingReport messages={props.messages || defaultMessages}
        onChange={props.onNekoPowerAskWaitingChange} />
      <NekoTooltipLayer />
    </ChatScreenVisibilityProvider>
  );
}

function CompactChatApp({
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
  messageListAriaLabel: _messageListAriaLabel,
  composerToolsAriaLabel: _composerToolsAriaLabel,
  composerHidden = false,
  composerDisabled = false,
  compactInputLocked = false,
  catLocalTextOnly = false,
  chatSurfaceMode = 'compact',
  compactMinimizeCancelSeq = 0,
  compactChatState,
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
  theaterPresentation = { active: false, phase: 'inactive' } as TheaterPresentation,
  onMessageAction,
  onComposerImportImage,
  onComposerScreenshot,
  onComposerRemoveAttachment,
  onComposerSubmit,
  onTheaterSubmit,
  onAvatarInteraction,
  onAvatarToolStateChange,
  onJukeboxClick,
  // Retained for host API compatibility; export lives outside the compact
  // surface now, so this handler is currently unused (the `_` prefix opts it
  // out of unused-var lint).
  onExportConversationClick: _onExportConversationClick,
  onTranslateToggle,
  onGalgameModeToggle,
  onGalgameOptionSelect,
  onTheaterSuggestedInputSelect,
  onTheaterEnd,
  choicePrompt = null,
  onChoiceSelect,
  visitBar = null,
  onVisitBarAction,
  avatarToolMenuOpenRequest = null,
  compactToolFanOpenRequest = null,
  compactHistoryOpenRequest = null,
  onCompactChatStateChange,
  onCompactMinimizeRequest,
  rollbackDraft,
  _rollbackKey,
  _avatarToolDeactivationKey,
}: ChatWindowProps) {
  const { hiddenMessageIds, isMessageHidden } = useChatScreenVisibility();
  const localAvatarToolCatalog = useLocalAvatarToolCatalog();
  const toolIconItems = localAvatarToolCatalog.registry.items;

  const [draft, setDraft] = useState('');
  const [catDraft, setCatDraft] = useState('');
  const [theaterDraft, setTheaterDraft] = useState('');
  const theaterActive = theaterPresentation.active === true;
  const visibleDraft = theaterActive ? theaterDraft : (catLocalTextOnly ? catDraft : draft);
  const guideChatButtonsLocked = useGuideChatButtonLock();
  const compactTextEntryLocked = composerDisabled || compactInputLocked || guideChatButtonsLocked
    || (theaterActive && (theaterPresentation.sessionEnded === true
      || !['awaiting_player', 'performing'].includes(theaterPresentation.phase)));
  const theaterReplyPending = theaterActive
    && ['loading', 'evaluating'].includes(theaterPresentation.phase);
  const theaterFreeInputHint = theaterActive && !compactTextEntryLocked
    && theaterPresentation.phase === 'awaiting_player'
    && !theaterPresentation.errorMessage
    && !(theaterPresentation.suggestedInputs ?? []).length
    ? i18n('theater.freeInputHint', 'No suggested options this time~')
    : '';
  const [toolMenuOpen, setToolMenuOpen] = useState(false);
  const [avatarToolManagerOpen, setAvatarToolManagerOpen] = useState(false);
  const [avatarToolManagerAnchorRect, setAvatarToolManagerAnchorRect] = useState<AvatarToolManagerAnchorRect | null>(null);
  const appShellRef = useRef<HTMLElement | null>(null);
  const toolMenuRef = useRef<HTMLDivElement | null>(null);
  const compactInputShellRef = useRef<HTMLDivElement | null>(null);
  const compactInputToolToggleRef = useRef<HTMLButtonElement | null>(null);
  const compactInputToolFanRef = useRef<HTMLDivElement | null>(null);
  const compactToolRowLayoutDeadlineRef = useRef<number | null>(null);
  const compactAvatarToolButtonRef = useRef<HTMLButtonElement | null>(null);
  const compactToolRowScrollRef = useRef<HTMLDivElement | null>(null);
  // Keep the original click-to-open and drag-to-move gestures on the input controls.
  const compactToolOriginDragRef = useRef<{
    pointerId: number;
    startClientX: number;
    startClientY: number;
    startScreenX: number;
    startScreenY: number;
    moved: boolean;
    hostDragEnded?: boolean;
    primeEnded?: boolean;
    lastForwardedClientX?: number;
    lastForwardedClientY?: number;
    lastForwardedScreenX?: number;
    lastForwardedScreenY?: number;
    captureTarget: Element | null;
    // 同一次按下冒泡到外层时 nativeEvent 相同；任务栏松手丢失 pointerup 后的新按下是另一个事件。
    nativeEvent?: Event;
  } | null>(null);
  const compactToolOriginDocumentCleanupRef = useRef<(() => void) | null>(null);
  const compactToolOriginSuppressClickRef = useRef(false);
  const compactInputToolFanOpenIntentRef = useRef<'click' | 'hover' | null>(null);
  const compactInputToolFanOpenRef = useRef(false);
  const compactInputToolFanHoverInsideRef = useRef(false);
  const compactInputToolFanSuppressHoverUntilLeaveRef = useRef(false);
  const compactInputRef = useRef<HTMLTextAreaElement | null>(null);
  const compactChoiceLayerRef = useRef<HTMLDivElement | null>(null);
  const compactVisitLayerRef = useRef<HTMLDivElement | null>(null);
  const draftRef = useRef(visibleDraft);
  const compactPreviewTextVisibleRef = useRef('');
  const previousCompactPreviewTextRef = useRef('');
  const compactPreviewTextRef = useRef<HTMLSpanElement | null>(null);
  const compactSpeechVisibleLengthRef = useRef(0);
  const compactSpeechPlaybackStartedRef = useRef(false);
  const compactSpeechAnimationFrameRef = useRef<number | null>(null);
  const compactSpeechRevealCarryRef = useRef(0);
  const compactSpeechLastFrameTimeRef = useRef(0);
  const compactSpeechPreviewIdRef = useRef('');
  const compactSpeechPreviewTextRef = useRef('');
  const compactSpeechPreviewTurnIdRef = useRef('');
  const activeCompactGameSessionIdRef = useRef('');
  const compactAssistantTurnGameSessionIdRef = useRef('');
  // Identity of the turn the speech reveal is currently walking through (the
  // preview's turnStartId). Updated when the preview re-keys (messageId change),
  // so it holds the *previous* turn's anchor at the moment a new bubble arrives
  // — used to tell an appended bubble (same turn → keep revealing) from a
  // brand-new turn (rewind to the start) without text-prefix guessing.
  const compactSpeechRevealTurnIdRef = useRef('');
  const compactSpeechFallbackRevealRef = useRef(false);
  const compactSpeechFallbackTimerRef = useRef<number | null>(null);
  const isCompactSurfaceRef = useRef(false);
  const speechPlaybackStateRef = useRef<SpeechPlaybackState | null>(null);
  const [compactPreviewTextVisible, setCompactPreviewTextVisible] = useState('');
  const [compactSpeechVisibleLength, setCompactSpeechVisibleLength] = useState(0);
  const [compactSpeechFallbackRevealActive, setCompactSpeechFallbackRevealActive] = useState(false);
  const [speechPlaybackState, setSpeechPlaybackState] = useState<SpeechPlaybackState | null>(null);
  const [compactCaptionState, setCompactCaptionState] = useState<CompactCaptionState | null>(null);
  useEffect(() => {
    const resetCompactPreview = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      const streamingTurnIds = detail?.historyRestore === true && detail.conversationReset === false
        && Array.isArray(detail.streamingTurnIds) ? detail.streamingTurnIds : [];
      setCompactCaptionState(current => current && !current.isEnded && streamingTurnIds.includes(current.turnId) ? current : null);
      if (!streamingTurnIds.includes(compactSpeechPreviewTurnIdRef.current)) {
        compactSpeechPreviewIdRef.current = '';
        compactSpeechPreviewTextRef.current = '';
        compactSpeechPreviewTurnIdRef.current = '';
      }
      // An empty host replacement also starts a fresh conversation. Keep the
      // turn guard during ordinary snapshots, which may contain stale streams.
      if (event.type === 'react-chat-window:messages-cleared'
        || detail?.conversationReset === true
        || (event.type === 'react-chat-window:set-messages'
          && Array.isArray(detail?.messages) && detail.messages.length === 0)) {
        setCompactAssistantStreamingGap(null);
      }
    };
    const events = ['react-chat-window:messages-cleared', 'react-chat-window:set-messages', 'react-chat-window:messages-replaced'];
    events.forEach(name => window.addEventListener(name, resetCompactPreview));
    return () => events.forEach(name => window.removeEventListener(name, resetCompactPreview));
  }, []);
  const [compactAssistantStreamingGap, setCompactAssistantStreamingGap] = useState<{
    turnId: string;
    acceptStreaming: boolean;
    // `turn-ending` only seals the current sentence; `turn-end` closes the
    // whole turn. Keep those phases separate so a terminal, text-less mirror
    // turn can release the empty-state copy without exposing stale streams.
    turnEnded: boolean;
  } | null>(null);
  const [compactInputToolFanOpen, setCompactInputToolFanOpen] = useState(false);
  // 环位转角是组件级 state：会话内（组件存活期间）一直延续上次滚到的位置，
  // 但不持久化到 localStorage —— 页面刷新/组件重挂时会随初值复位到环位 0（默认布局）。
  const [compactSurfaceResizeWidth, setCompactSurfaceResizeWidth] = useState<number | null>(null);
  // Focus 凝神: subtle cognition indicator. Driven by the backend `focus_state`
  // ws message (app-websocket.js → 'neko-focus-state' CustomEvent). Inert by
  // default — the backend only emits it when FOCUS_MODE_ENABLED.
  const [focusActive, setFocusActive] = useState(false);
  // 凝神 thinking-dots: backend pulses `focus_thinking` (app-websocket.js →
  // 'neko-focus-thinking') while a Focus turn thinks-on but hasn't spoken yet.
  const [focusThinking, setFocusThinking] = useState(false);
  const [compactHistorySlotHeight, setCompactHistorySlotHeight] = useState<number | null>(readPersistedCompactHistorySlotHeight);
  const [compactHistoryResizeActive, setCompactHistoryResizeActive] = useState(false);
  const [compactHistoryResizeContentLocked, setCompactHistoryResizeContentLocked] = useState(false);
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
  const compactExportHistoryGeometryStateRef = useRef<{ mounted: boolean; open: boolean } | null>(null);
  // 折叠进行中：点最小化时置 true → 蓝条（历史区开关）淡出（#2）+ 胶囊右→左擦除收走。mode 切到
  // minimized 后由下方 useEffect 复位。展开进行中：minimized→compact 时置 true → 胶囊左→右展开 reveal。
  // 这两个擦除/reveal 类必须由 React state 写进 className（而非 host/preload 用 classList 加）—— 否则
  // React 重渲染会用 JSX className 覆盖、把类删掉，导致动画被打断、胶囊瞬跳（偶发"展开销毁闪一下"）。
  const [compactCollapsing, setCompactCollapsing] = useState(false);
  const [compactExpanding, setCompactExpanding] = useState(false);
  const prevChatSurfaceModeRef = useRef(chatSurfaceMode);
  // 折叠时若历史区是开的，记下「恢复后应重新打开历史区」。配合 closeCompactExportHistory
  // ({persist:false})：折叠只播收回动画、不写偏好，恢复（minimized→compact）时据此重开。
  const compactHistoryReopenAfterRestoreRef = useRef(false);
  const theaterHistoryRestoreRef = useRef<{ open: boolean; mounted: boolean } | null>(null);
  // host 折叠取消序号上次值，用于检测「取消」事件（见下方 useLayoutEffect）。
  const prevCompactMinimizeCancelSeqRef = useRef(compactMinimizeCancelSeq);
  const compactSurfaceResizeStateRef = useRef<CompactSurfaceResizeState | null>(null);
  const compactHistoryResizeStateRef = useRef<CompactHistoryResizeState | null>(null);
  const compactHistoryVisibilitySuppressClickRef = useRef(false);
  const compactExportHistoryUnmountTimerRef = useRef<number | null>(null);
  const submittingRef = useRef(false);
  const composerIsComposingRef = useRef(false);
  const composerImeCommitPendingRef = useRef(false);
  const composerEnterCycleActiveRef = useRef(false);
  const composerEnterCycleImeRef = useRef(false);
  const composerEnterCycleShiftRef = useRef(false);
  const composerEnterCycleLineBreakRef = useRef(false);
  const composerEnterCycleDraftRef = useRef('');
  const composerExplicitPointerSubmitRef = useRef(false);
  const lastRollbackKeyRef = useRef('');
  const lastAvatarToolMenuOpenRequestIdRef = useRef('');
  const lastCompactToolFanOpenRequestIdRef = useRef('');
  const lastCompactHistoryOpenRequestIdRef = useRef('');
  const lastTheaterDraftRestoreIdRef = useRef('');
  const compactInputHasPayload = visibleDraft.trim().length > 0
    || (!theaterActive && !catLocalTextOnly && composerAttachments.length > 0);
  const canSubmit = !compactTextEntryLocked && compactInputHasPayload;

  useEffect(() => {
    if (!theaterActive) {
      setTheaterDraft('');
      lastTheaterDraftRestoreIdRef.current = '';
      return;
    }
    const restore = theaterPresentation.draftRestore;
    if (!restore?.id || restore.id === lastTheaterDraftRestoreIdRef.current) return;
    lastTheaterDraftRestoreIdRef.current = restore.id;
    setTheaterDraft(restore.text);
  }, [theaterActive, theaterPresentation.draftRestore]);

  useEffect(() => {
    if (theaterActive) return;
    const restore = theaterPresentation.ordinaryDraftRestore;
    // 主页面可能在演绎期间重挂 React，这里只恢复进入小剧场前保存的普通聊天草稿。
    if (!restore || !claimOrdinaryDraftRestore(restore.id)) return;
    setDraft(restore.text);
  }, [theaterActive, theaterPresentation.ordinaryDraftRestore]);
  const avatarToolRuntime = useAvatarToolRuntime({
    composerHidden,
    composerDisabled,
    interactionDisabled: guideChatButtonsLocked,
    deactivationKey: _avatarToolDeactivationKey,
    onInteraction: onAvatarInteraction,
    onStateChange: onAvatarToolStateChange,
    getToolLabel: getToolItemLabel,
    avatarName: assistantName,
    onDeactivate: () => setToolMenuOpen(false),
    registry: localAvatarToolCatalog.registry,
  });
  const activeAvatarToolId = avatarToolRuntime.activeToolId;
  const activeToolItem = avatarToolRuntime.activeTool;
  const effectiveAvatarToolVariant = avatarToolRuntime.effectiveVariant;
  const clearActiveAvatarToolSelection = avatarToolRuntime.clearTool;
  const handleAvatarQuickbarToolClick = avatarToolRuntime.selectTool;
  const {
    activeToolIds: activeAvatarToolIds,
    saveSlots,
    restoreDefaultsInMemory,
    applyEditorResult,
    deleteLocalTool,
  } = useAvatarToolSurfaceSlots({
    catalog: localAvatarToolCatalog,
    activeToolId: activeAvatarToolId,
    clearActiveTool: clearActiveAvatarToolSelection,
    managerOpen: avatarToolManagerOpen,
    surface: 'compact',
  });

  const handleAvatarToolManagerSave = useCallback((toolIds: AvatarToolId[]) => {
    saveSlots(toolIds);
    setAvatarToolManagerOpen(false);
  }, [saveSlots]);

  const handleAvatarToolEditorResult = useCallback((result: AvatarToolEditorResultMessage) => {
    applyEditorResult(result);
    // 猫咪本地文字模式下道具入口整体隐藏，编辑器窗口回传的结果只落槽位，不把管理弹窗拉起来。
    if (!catLocalTextOnly) setAvatarToolManagerOpen(true);
  }, [applyEditorResult, catLocalTextOnly]);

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
  const compactExportControlsVisible = compactExportHistoryOpen && compactExportControlsOpen;
  const compactExportHistoryToggleLabel = compactExportHistoryOpen
    ? i18n('chat.compactHistoryToggleClose', 'Hide history')
    : i18n('chat.compactHistoryToggleOpen', 'Show history');
  const compactExportControlsButtonLabel = i18n(
    'chat.compactHistoryExport',
    'Export conversation history',
  );
  // 临时邀请与 Galgame 选项复用同一块胶囊锚点区域；两者同时存在时优先显示邀请，
  // 避免在一个紧凑输入区里叠放两组选项。
  const compactChoiceInteractionsAllowed = !composerHidden && !catLocalTextOnly;
  const theaterSuggestedOptions: GalgameOption[] = theaterActive
    && (theaterPresentation.phase === 'awaiting_player' || theaterPresentation.phase === 'performing')
    && theaterDraft.trim().length === 0
    ? (theaterPresentation.suggestedInputs ?? []).slice(0, 3).map((text, index) => ({
        label: String.fromCharCode(65 + index),
        text,
      }))
    : [];
  const theaterOptionsVisible = compactChoiceInteractionsAllowed && theaterSuggestedOptions.length > 0
    && typeof onTheaterSuggestedInputSelect === 'function';
  const choicePromptHasOptions = compactChoiceInteractionsAllowed && !theaterActive
    && !!(choicePrompt && choicePrompt.options.length > 0);
  // The compact bubble closes with its layer, so it records the answer as
  // already settled: the full surface then shows the one-line trace directly.
  const recordInviteResolution = useMiniGameInviteResolutionRecorder(
    choicePromptHasOptions && choicePrompt.source === 'mini_game_invite' ? choicePrompt.sessionId || '' : null,
  );
  const galgameOptionsVisible =
    compactChoiceInteractionsAllowed && !theaterActive && galgameModeEnabled && !choicePromptHasOptions
    && (galgameOptionsLoading || galgameOptions.length > 0);
  const galgameStyleOptionsVisible = theaterOptionsVisible || galgameOptionsVisible;
  const visibleGalgameStyleOptions = theaterOptionsVisible ? theaterSuggestedOptions : galgameOptions;
  const visibleGalgameStyleLoading = !theaterOptionsVisible && galgameOptionsLoading;
  const compactSurfaceChoicesVisible = choicePromptHasOptions || galgameStyleOptionsVisible;
  const isCompactSurface = chatSurfaceMode !== 'minimized';
  // compactChatState 受控时跟随外部 prop；未受控（独立挂载 / 开发预览 main.tsx）时用
  // 内部 state 兜底，让字幕胶囊点击能真正切到输入态，而不是停在胶囊里出不来喵。
  const isCompactChatStateControlled = compactChatState !== undefined;
  const [uncontrolledCompactChatState, setUncontrolledCompactChatState] =
    useState<CompactChatState>('default');
  const requestedCompactChatState = compactChatState ?? uncontrolledCompactChatState;
  const effectiveCompactChatState = isCompactSurface
    ? getEffectiveCompactChatState(requestedCompactChatState, compactSurfaceChoicesVisible, composerHidden)
    : requestedCompactChatState;
  const getCompactSurfaceResizeMaxAvailableWidth = useCallback(() => {
    const desktopWindow = window as typeof window & {
      __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
    };
    const workAreaWidth = Number(desktopWindow.__nekoDesktopCompactLayout?.workArea?.width);
    if (Number.isFinite(workAreaWidth) && workAreaWidth > 0) {
      return workAreaWidth;
    }
    return window.innerWidth || COMPACT_SURFACE_RESIZE_MIN_WIDTH + COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER;
  }, []);
  const getCompactSurfaceResizeMinAvailableWidth = useCallback(() => (
    !document.body?.classList.contains('electron-chat-window')
      && !document.body?.classList.contains('lanlan-pet-mode')
      && !(window as typeof window & { __LANLAN_IS_ELECTRON_PET__?: boolean }).__LANLAN_IS_ELECTRON_PET__
      && window.innerWidth <= 768
      ? COMPACT_SURFACE_RESIZE_MOBILE_MIN_WIDTH
      : COMPACT_SURFACE_RESIZE_MIN_WIDTH
  ), []);
  const getCompactSurfaceResizeViewportGutter = useCallback(() => (
    !document.body?.classList.contains('electron-chat-window')
      && !document.body?.classList.contains('lanlan-pet-mode')
      && !(window as typeof window & { __LANLAN_IS_ELECTRON_PET__?: boolean }).__LANLAN_IS_ELECTRON_PET__
      && window.innerWidth <= 768
      ? COMPACT_SURFACE_RESIZE_MOBILE_VIEWPORT_GUTTER
      : COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER
  ), []);
  const getClampedCompactSurfaceResizeWidth = useCallback((width: number) => (
    clampCompactSurfaceResizeWidth(
      width,
      getCompactSurfaceResizeMaxAvailableWidth(),
      getCompactSurfaceResizeMinAvailableWidth(),
      getCompactSurfaceResizeViewportGutter(),
    )
  ), [
    getCompactSurfaceResizeMaxAvailableWidth,
    getCompactSurfaceResizeMinAvailableWidth,
    getCompactSurfaceResizeViewportGutter,
  ]);
  const getClampedCompactSurfaceResizeWidthForSide = useCallback((
    side: CompactSurfaceResizeSide,
    width: number,
    resizeState?: CompactSurfaceResizeState | null,
  ) => {
    const desktopWindow = window as typeof window & {
      __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
    };
    const workArea = desktopWindow.__nekoDesktopCompactLayout?.workArea;
    const areaX = Number(workArea?.x);
    const areaWidth = Number(workArea?.width);
    if (
      resizeState
      && isDesktopCompactSurfaceLayoutActive()
      && Number.isFinite(areaX)
      && Number.isFinite(areaWidth)
      && areaWidth > 0
    ) {
      const edgePad = COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER / 2;
      const areaLeft = areaX + edgePad;
      const areaRight = areaX + areaWidth - edgePad;
      const maxWidth = side === 'left'
        ? resizeState.anchorRightScreen - areaLeft
        : areaRight - resizeState.anchorLeftScreen;
      if (Number.isFinite(maxWidth) && maxWidth > 0) {
        const viewportGutter = getCompactSurfaceResizeViewportGutter();
        return clampCompactSurfaceResizeWidth(
          width,
          maxWidth + viewportGutter,
          getCompactSurfaceResizeMinAvailableWidth(),
          viewportGutter,
        );
      }
    }
    return getClampedCompactSurfaceResizeWidth(width);
  }, [
    getCompactSurfaceResizeMinAvailableWidth,
    getCompactSurfaceResizeViewportGutter,
    getClampedCompactSurfaceResizeWidth,
  ]);
  const getCurrentCompactSurfaceWidth = useCallback(() => {
    const frameWidth = compactInputShellRef.current
      ?.querySelector<HTMLElement>('.compact-chat-surface-frame, [data-compact-geometry-part="inputBody"], [data-compact-geometry-part="capsuleBody"]')
      ?.getBoundingClientRect().width;
    if (Number.isFinite(frameWidth) && frameWidth && frameWidth > 0) {
      return getClampedCompactSurfaceResizeWidth(frameWidth);
    }
    const desktopLayout = (window as typeof window & {
      __nekoDesktopCompactLayout?: {
        surfaceScreenRect?: {
          width?: number;
        } | null;
      } | null;
    }).__nekoDesktopCompactLayout;
    const desktopSurfaceWidth = Number(desktopLayout?.surfaceScreenRect?.width);
    if (isDesktopCompactSurfaceLayoutActive() && Number.isFinite(desktopSurfaceWidth) && desktopSurfaceWidth > 0) {
      return getClampedCompactSurfaceResizeWidth(desktopSurfaceWidth);
    }
    const rectWidth = compactInputShellRef.current?.getBoundingClientRect().width;
    if (Number.isFinite(rectWidth) && rectWidth && rectWidth > 0) {
      return getClampedCompactSurfaceResizeWidth(rectWidth);
    }
    const cssWidth = Number.parseFloat(
      window.getComputedStyle(document.documentElement).getPropertyValue('--compact-surface-width'),
    );
    if (Number.isFinite(cssWidth) && cssWidth > 0) {
      return getClampedCompactSurfaceResizeWidth(cssWidth);
    }
    return getClampedCompactSurfaceResizeWidth(COMPACT_SURFACE_DEFAULT_WIDTH);
  }, [getClampedCompactSurfaceResizeWidth]);
  const getCurrentCompactSurfaceFrameRect = useCallback(() => {
    const shell = compactInputShellRef.current;
    const rect = shell
      ?.querySelector<HTMLElement>('.compact-chat-surface-frame, [data-compact-geometry-part="inputBody"], [data-compact-geometry-part="capsuleBody"]')
      ?.getBoundingClientRect();
    if (
      rect
      && Number.isFinite(rect.left)
      && Number.isFinite(rect.top)
      && Number.isFinite(rect.width)
      && Number.isFinite(rect.height)
      && rect.width > 0
      && rect.height > 0
    ) {
      return rect;
    }
    const shellRect = shell?.getBoundingClientRect();
    if (
      shellRect
      && Number.isFinite(shellRect.left)
      && Number.isFinite(shellRect.top)
      && Number.isFinite(shellRect.width)
      && Number.isFinite(shellRect.height)
      && shellRect.width > 0
      && shellRect.height > 0
    ) {
      return shellRect;
    }
    return null;
  }, []);
  const compactSurfaceEffectiveWidth = isCompactSurface
    && compactSurfaceResizeWidth !== null
    ? getClampedCompactSurfaceResizeWidth(compactSurfaceResizeWidth)
    : null;
  // 串门工具条使用独立 Portal，不能改变 Galgame 选项原本的上下布局。
  const visitBarVisible = isCompactSurface
    && !catLocalTextOnly
    && !theaterActive
    && !!visitBar
    && (!!visitBar.badge || visitBar.actions.length > 0);
  const compactChoiceLayerOpen = isCompactSurface && compactSurfaceChoicesVisible;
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
  const openCompactExportHistory = useCallback((opts?: { persist?: boolean }) => {
    clearCompactExportHistoryUnmountTimer();
    setCompactExportHistoryClosingMessages(null);
    setCompactExportHistoryMounted(true);
    setCompactExportHistoryOpen(true);
    if (opts?.persist !== false) persistCompactExportHistoryOpen(true);
    setCompactExportAutoScrollToBottom(true);
  }, [clearCompactExportHistoryUnmountTimer]);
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
  // 展开 reveal：minimized → compact（恢复）时置 compactExpanding → 胶囊左→右展开（React state 写
   // className，不被覆盖）。~340ms 后复位。prev ref 仅在此 effect（deps 只 mode）更新，准确跟踪模式变化。
   // 用 useLayoutEffect 而非 useEffect：passive effect 在首帧绘制后才置 compactExpanding，胶囊会先
   // 无 mask 全显一帧再重启擦除（Codex P2）。Electron 路径有壳侧 opacity-0 稳定门挡着看不出，但 web
   // compact 路径没有那道门，layout effect 让首帧绘制前就挂上 mask，消除 web 端首帧闪。仅提前 1 帧，
   // 340ms 擦除时长不变，prev ref 无其它时序读者 → 无竞态。
  useLayoutEffect(() => {
    const prev = prevChatSurfaceModeRef.current;
    prevChatSurfaceModeRef.current = chatSurfaceMode;
    // 重新进入 compact（从 minimized 或 full）时消费历史区重开请求（折叠时 persist:false 记下的）。
    // 不限于 minimized→compact——经公开 setChatSurfaceMode 的 minimized→full→compact 间接恢复也要重开，
    // 否则历史区该开没开、而偏好其实仍是开（Codex P2）。ref 仅在「带历史区折叠」时置位，无请求不触发。
    // 注意用 prev!=='compact' 而非裸 mode==='compact'：折叠点击当帧 mode 仍是 compact，裸判会立即把刚
    // 关掉的历史区又开回来。
    if (chatSurfaceMode === 'compact' && prev !== 'compact'
      && compactHistoryReopenAfterRestoreRef.current) {
      compactHistoryReopenAfterRestoreRef.current = false;
      openCompactExportHistory({ persist: false }); // restore 重开不持久化：manual-open OPEN_KEY 本就 true（幂等），教程临时展开不变成偏好
    }
    // 方向性 reveal 擦除只在毛线球 minimized→compact 恢复时播（full→compact 不播）。~340ms 后复位。
    // useLayoutEffect 让首帧绘制前就挂 mask，消除 web 端首帧闪（壳侧有 opacity-0 门、Electron 看不出）。
    if (prev === 'minimized' && chatSurfaceMode === 'compact') {
      setCompactExpanding(true);
      const t = window.setTimeout(() => setCompactExpanding(false), 340);
      return () => window.clearTimeout(t);
    }
    return undefined;
  }, [chatSurfaceMode, openCompactExportHistory]);
  // 折叠完成（mode→minimized）后复位 compactCollapsing：此刻蓝条/胶囊已随 isCompactSurface 卸载，
  // 复位无视觉副作用，只为下次恢复干净。
  useEffect(() => {
    if (chatSurfaceMode === 'minimized' && compactCollapsing) {
      setCompactCollapsing(false);
    }
  }, [chatSurfaceMode, compactCollapsing]);
  // 展开被打断时复位 compactExpanding：展开 reveal 是「minimized→compact 置 expanding→true，340ms
  // 后复位」。若这 340ms 内 mode 又被切走（如公开 setChatSurfaceMode('full') / setViewProps），上面
  // 展开 effect 的 cleanup 取消了那次 setCompactExpanding(false)，而该转换不是从这里发起 → expanding
  // 残留 true 带进后续 compact 渲染，令 full→compact 重放/保留展开 mask（Codex P2）。离开 compact 即复位。
  useEffect(() => {
    if (chatSurfaceMode !== 'compact' && compactExpanding) {
      setCompactExpanding(false);
    }
  }, [chatSurfaceMode, compactExpanding]);
  // 安全兜底：折叠流程是「compact 态置 collapsing→true，host ~280ms 后把 mode 切 minimized，
  // 上面的 minimized 复位 effect 清掉 collapsing」。但若这 280ms 内窗口被关闭 / 折叠被取消，
  // mode 永远到不了 minimized，collapsing 会卡在 true；而 host 的 closeWindow 是隐藏而非卸载
  // React 树，重开时复用同一组件 → 胶囊带着 neko-compact-collapsing 的 mask 卡在不可见末态
  // （Codex P2）。这里挂一道超过擦除时长（280ms wipe）的兜底超时确保复位：正常折叠会在
  // mode→minimized 时先复位、cleanup 清掉本超时（永不触发）；仅在取消场景兜底，此时窗口已隐藏，
  // 复位无可见副作用。
  useEffect(() => {
    if (!compactCollapsing) return undefined;
    const t = window.setTimeout(() => {
      setCompactCollapsing(false);
      // 折叠被取消（mode 没到 minimized，故正常的 minimized→compact 重开路径不会触发）→ 若折叠时
      // 用 persist:false 关掉了历史区，这里把它恢复回开，否则历史区会被一次未完成的折叠永久收起、
      // 而持久化偏好其实仍是开的（Codex P2）。openCompactExportHistory 在非 compact 态仅置状态、
      // 不渲染（受 isCompactSurface 门控），无副作用。正常折叠走 minimized→compact 重开、不到这里。
      if (compactHistoryReopenAfterRestoreRef.current) {
        compactHistoryReopenAfterRestoreRef.current = false;
        openCompactExportHistory({ persist: false }); // restore 重开不持久化：manual-open OPEN_KEY 本就 true（幂等），教程临时展开不变成偏好
      }
    }, 600);
    return () => window.clearTimeout(t);
  }, [compactCollapsing, openCompactExportHistory]);
  // host 折叠取消序号变化 = 一次进行中的折叠被取消（如 280ms 折叠延时内 closeWindow）。host 关窗
  // 只隐藏 overlay、React 树与 state 存活；重开时该 prop 携新值到达。用 useLayoutEffect 在重开
  // 首帧绘制前立即复位 compactCollapsing 并恢复历史区——否则要等上面 600ms 兜底，快速「关→重开」
  // 会让 compact 表面带着擦除 mask 的不可见 forwards 末态 + 历史区临时关闭重新出现（Codex P2）。
  // 600ms 兜底保留作为「取消后一直没重开」场景的更晚双保险。
  useLayoutEffect(() => {
    if (compactMinimizeCancelSeq === prevCompactMinimizeCancelSeqRef.current) return;
    prevCompactMinimizeCancelSeqRef.current = compactMinimizeCancelSeq;
    setCompactCollapsing(false);
    if (compactHistoryReopenAfterRestoreRef.current) {
      compactHistoryReopenAfterRestoreRef.current = false;
      openCompactExportHistory({ persist: false }); // restore 重开不持久化：manual-open OPEN_KEY 本就 true（幂等），教程临时展开不变成偏好
    }
  }, [compactMinimizeCancelSeq, openCompactExportHistory]);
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
    if (isCompactSurface) return;
    setAvatarToolManagerOpen(false);
    setAvatarToolManagerAnchorRect(null);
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
  const surfaceModeClassName = `chat-surface-mode-${chatSurfaceMode}`;
  const compactMessagePreviewFromMessages = useMemo(
    () => getCompactMessagePreview(messages.filter(message => !isMessageHidden(message))),
    [messages, isMessageHidden],
  );
  const compactCaptionPreview = useMemo<CompactMessagePreview | null>(() => {
    if (!compactCaptionState?.turnId || !compactCaptionState.text) {
      return null;
    }
    const captionMessageId = `compact-caption:${compactCaptionState.turnId}`;
    if (hiddenMessageIds.has(captionMessageId)) return null;
    return {
      messageId: captionMessageId,
      turnStartId: captionMessageId,
      turnId: compactCaptionState.turnId,
      author: 'Neko',
      text: compactCaptionState.text,
      fullText: compactCaptionState.text,
      isStreaming: !compactCaptionState.isEnded,
      isAssistant: true,
      isGuide: false,
    };
  }, [compactCaptionState, hiddenMessageIds]);
  // 小剧场演绎统一写入历史气泡，胶囊只保留玩家输入职责，不再承担旁白或对白预览。
  const compactMessagePreview = theaterActive
    ? null
    : compactCaptionPreview || compactMessagePreviewFromMessages;
  const compactMatchedSpeechPlaybackState = isSpeechPlaybackStateForCompactPreview(
    speechPlaybackState,
    compactMessagePreview,
  ) ? speechPlaybackState : null;
  const compactPreviewMatchesStreamingGap = !!compactAssistantStreamingGap
    && !!compactMessagePreview?.isAssistant
    && !!compactMessagePreview.isStreaming
    && !!compactMessagePreview.turnId
    && compactMessagePreview.turnId === compactAssistantStreamingGap.turnId;
  const compactPreservedSpeechMatchesEndingGap = !!compactAssistantStreamingGap
    && !compactAssistantStreamingGap.acceptStreaming
    && !!compactSpeechPreviewTurnIdRef.current
    && compactSpeechPreviewTurnIdRef.current === compactAssistantStreamingGap.turnId;
  const compactSuppressAssistantFallback = !!compactAssistantStreamingGap
    && !compactPreviewMatchesStreamingGap
    && !compactPreservedSpeechMatchesEndingGap;
  const compactRestoreEmptyStateAfterTurnEnd = compactSuppressAssistantFallback
    && compactAssistantStreamingGap.turnEnded;
  const compactPreservedSpeechActive = !theaterActive
    && !compactMessagePreview
    && !compactSuppressAssistantFallback
    && !!compactSpeechPreviewIdRef.current
    && !hiddenMessageIds.has(compactSpeechPreviewIdRef.current)
    && !!compactSpeechPreviewTextRef.current;
  const compactSpeechModeActive = compactPreservedSpeechActive
    || (!compactSuppressAssistantFallback
    && !!compactMessagePreview?.isAssistant
    && !!compactMessagePreview?.messageId
    && !compactMessagePreview.isGuide
    && (
      compactMessagePreview.isStreaming
      || compactSpeechPreviewIdRef.current === compactMessagePreview.messageId
    ));
  const compactSpeechPreservedText = (compactSpeechModeActive && !compactMessagePreview?.isStreaming)
    ? compactSpeechPreviewTextRef.current
    : '';
  const compactEmptyStateText = guideChatButtonsLocked
    ? ''
    : theaterFreeInputHint || (composerHidden
      ? i18n('chat.companionEmptyState', getChatCompanionEmptyStateFallback())
      : i18n('chat.emptyState', getChatEmptyStateFallback()));
  const compactPreviewText = compactSuppressAssistantFallback
    ? compactRestoreEmptyStateAfterTurnEnd
      ? compactEmptyStateText
      : ''
    : compactSpeechModeActive
      ? (
        compactMessagePreview?.isStreaming
          ? compactMessagePreview?.fullText || ''
          : compactSpeechPreservedText || compactMessagePreview?.fullText || ''
      )
      : compactMessagePreview?.text
      || compactEmptyStateText;
  const compactPreviewIsStreaming = compactSpeechModeActive;
  const compactPreviewAllowsScroll = compactPreviewIsStreaming || !!compactMessagePreview?.isGuide;
  const compactPreviewSpeechDuration = useMemo(() => {
    if (!compactPreviewIsStreaming || !compactMatchedSpeechPlaybackState) {
      return null;
    }
    const audioDuration = compactMatchedSpeechPlaybackState.playbackEndAudioTime
      - compactMatchedSpeechPlaybackState.playbackStartAudioTime;
    if (!Number.isFinite(audioDuration) || audioDuration <= 0.05) {
      return null;
    }
    return getCompactSpeechRevealDuration(compactPreviewText.length, audioDuration);
  }, [compactMatchedSpeechPlaybackState, compactPreviewIsStreaming, compactPreviewText.length]);
  const compactPreviewDisplayText = useMemo(() => {
    if (!compactPreviewIsStreaming) {
      if (!compactPreviewText) {
        return '';
      }
      return compactPreviewTextVisible || compactPreviewText;
    }
    const visibleLength = Math.min(compactPreviewText.length, compactSpeechVisibleLength);
    if (visibleLength <= 0) {
      return '';
    }
    return compactPreviewText.slice(0, visibleLength);
  }, [
    compactPreviewIsStreaming,
    compactPreviewSpeechDuration,
    compactSpeechVisibleLength,
    compactPreviewText,
    compactPreviewTextVisible,
  ]);
  const compactPreviewDisplayContent = useMemo(() => {
    if (!compactPreviewIsStreaming || !compactPreviewDisplayText) {
      return compactPreviewDisplayText;
    }
    const graphemes = splitCompactPreviewGraphemes(compactPreviewDisplayText);
    const latestIndex = graphemes.length - 1;
    if (latestIndex < 0) {
      return '';
    }
    const prefix = graphemes.slice(0, latestIndex).join('');
    const latestGrapheme = graphemes[latestIndex];
    const keyPrefix = compactMessagePreview?.turnStartId || compactMessagePreview?.messageId || 'compact-preview';
    return (
      <>
        {prefix}
        <span
          key={`${keyPrefix}:${latestIndex}:${latestGrapheme}`}
          className="compact-chat-capsule-glyph"
        >
          {latestGrapheme}
        </span>
      </>
    );
  }, [
    compactMessagePreview?.messageId,
    compactMessagePreview?.turnStartId,
    compactPreviewDisplayText,
    compactPreviewIsStreaming,
  ]);
  const overflowMenuAriaLabel = i18n('chat.composerOverflowMenu', '更多工具');
  const clearAvatarToolAriaLabel = i18n('chat.clearAvatarToolAriaLabel', '取消道具');

  useEffect(() => {
    draftRef.current = visibleDraft;
  }, [visibleDraft]);

  useReplyTailPresentation(
    messages,
    chatSurfaceMode === 'compact',
    compactMessagePreview?.turnId,
    compactCaptionState?.isEnded === true
      || (compactAssistantStreamingGap?.turnId === compactMessagePreview?.turnId
        && compactAssistantStreamingGap?.turnEnded === true),
    compactPreviewText,
    compactPreviewDisplayText,
    compactExportHistoryMounted && compactExportHistoryOpen,
  );

  useEffect(() => {
    compactPreviewTextVisibleRef.current = compactPreviewTextVisible;
  }, [compactPreviewTextVisible]);

  useEffect(() => {
    speechPlaybackStateRef.current = speechPlaybackState;
  }, [speechPlaybackState]);

  useEffect(() => {
    const handleAssistantTurnStart = (event: Event) => {
      const detail = (event as CustomEvent).detail as Record<string, unknown> | undefined;
      const turnId = detail?.turnId ? String(detail.turnId) : `assistant-gap-${Date.now()}`;
      const meta = detail?.meta && typeof detail.meta === 'object'
        ? detail.meta as Record<string, unknown>
        : undefined;
      const mirror = meta?.mirror && typeof meta.mirror === 'object'
        ? meta.mirror as Record<string, unknown>
        : undefined;
      const metaSource = meta?.source ? String(meta.source).trim() : '';
      const isGameMirror = metaSource === 'game_route'
        || metaSource === 'game_llm'
        || metaSource === 'game-llm-result';
      const mirroredGameSessionId = isGameMirror && mirror?.session_id
        ? String(mirror.session_id).trim()
        : '';
      // Only explicit mirror metadata owns a game turn. The active-window ref
      // can be stale until reconnect reconciliation completes, so inheriting it
      // would let an ordinary assistant response be cleared as game dialogue.
      compactAssistantTurnGameSessionIdRef.current = mirroredGameSessionId;
      setCompactCaptionState(current => (
        current?.turnId === turnId ? current : null
      ));
      setCompactAssistantStreamingGap({
        turnId,
        acceptStreaming: true,
        turnEnded: false,
      });
    };
    const settleCompactCaption = (turnId: string) => {
      setCompactCaptionState(current => (
        current?.turnId === turnId
          ? {
            ...current,
            isEnded: true,
          }
          : current
      ));
    };
    const handleAssistantTurnEnding = (event: Event) => {
      const detail = (event as CustomEvent).detail as Record<string, unknown> | undefined;
      const turnId = detail?.turnId ? String(detail.turnId) : `assistant-gap-ended-${Date.now()}`;
      settleCompactCaption(turnId);
      setCompactAssistantStreamingGap({
        turnId,
        acceptStreaming: false,
        turnEnded: false,
      });
    };
    const handleAssistantTurnEnd = (event: Event) => {
      const detail = (event as CustomEvent).detail as Record<string, unknown> | undefined;
      const turnId = detail?.turnId ? String(detail.turnId) : `assistant-gap-ended-${Date.now()}`;
      settleCompactCaption(turnId);
      setCompactAssistantStreamingGap({
        turnId,
        acceptStreaming: false,
        turnEnded: true,
      });
    };
    const handleGameWindowStateChange = (event: Event) => {
      const detail = (event as CustomEvent).detail as Record<string, unknown> | undefined;
      const sessionId = detail?.sessionId ? String(detail.sessionId).trim() : '';
      const gameType = detail?.gameType ? String(detail.gameType).trim() : '';
      if (detail?.action === 'opened') {
        if (sessionId && gameType) {
          activeCompactGameSessionIdRef.current = sessionId;
        }
        return;
      }
      if (detail?.action !== 'closed') {
        return;
      }
      // A reconnect reconciliation reports an inactive route without identity.
      // Consume that snapshot only when this component already tracks a game;
      // the same identity-less snapshot during ordinary chat remains a no-op.
      const trackedGameSessionId = compactAssistantTurnGameSessionIdRef.current
        || activeCompactGameSessionIdRef.current;
      const resolvedSessionId = sessionId && gameType
        ? sessionId
        : (!sessionId && !gameType ? trackedGameSessionId : '');
      if (!resolvedSessionId) {
        return;
      }
      if (activeCompactGameSessionIdRef.current === resolvedSessionId) {
        activeCompactGameSessionIdRef.current = '';
      }
      if (compactAssistantTurnGameSessionIdRef.current !== resolvedSessionId) {
        return;
      }
      compactAssistantTurnGameSessionIdRef.current = '';
      setCompactCaptionState(null);
      compactSpeechPreviewIdRef.current = '';
      compactSpeechPreviewTextRef.current = '';
      compactSpeechPreviewTurnIdRef.current = '';
      // Game mirrors may intentionally omit turn-end. Install a terminal gap
      // with a distinct id so stale game streams stay hidden while the normal
      // empty-state copy becomes visible immediately after the window closes.
      setCompactAssistantStreamingGap({
        turnId: `game-closed:${resolvedSessionId}`,
        acceptStreaming: false,
        turnEnded: true,
      });
    };
    const handleCompactCaptionUpdate = (event: Event) => {
      const detail = (event as CustomEvent).detail as Record<string, unknown> | undefined;
      const turnId = detail?.turnId ? String(detail.turnId) : '';
      const text = detail?.text ? normalizeCompactPreviewText(String(detail.text)) : '';
      const rawSegmentId = detail?.segmentId ?? detail?.segmentIndex;
      const explicitSegmentId = rawSegmentId !== undefined && rawSegmentId !== null && rawSegmentId !== ''
        ? String(rawSegmentId)
        : '';
      if (!turnId || !text) {
        return;
      }
      setCompactCaptionState(current => {
        if (!current || current.turnId !== turnId) {
          const segmentId = explicitSegmentId || 'legacy-segment-0';
          return {
            turnId,
            segmentId,
            lastSegmentText: text,
            segments: [{
              segmentId,
              text,
            }],
            text,
          };
        }
        const currentSegments = current.segments.length > 0
          ? current.segments
          : [{
            segmentId: current.segmentId || 'legacy-segment-0',
            text: current.lastSegmentText || current.text,
          }];
        const previousSegmentText = current.lastSegmentText || '';
        const segmentId = explicitSegmentId
          || (
            !previousSegmentText
            || text === previousSegmentText
            || text.startsWith(previousSegmentText)
            || previousSegmentText.startsWith(text)
              ? current.segmentId
              : `legacy-segment-${currentSegments.length}`
          );
        const existingSegmentIndex = currentSegments.findIndex(segment => segment.segmentId === segmentId);
        const nextSegments = existingSegmentIndex >= 0
          ? currentSegments.map((segment, index) => (
            index === existingSegmentIndex
              ? {
                segmentId,
                text,
              }
              : segment
          ))
          : currentSegments.concat({
            segmentId,
            text,
          });
        const nextText = normalizeCompactPreviewText(nextSegments.map(segment => segment.text).join(' '));
        return {
          turnId,
          segmentId,
          lastSegmentText: text,
          segments: nextSegments,
          text: nextText,
          isEnded: false,
        };
      });
    };

    window.addEventListener('neko-assistant-turn-start', handleAssistantTurnStart);
    window.addEventListener('neko-assistant-turn-ending', handleAssistantTurnEnding);
    window.addEventListener('neko-assistant-turn-end', handleAssistantTurnEnd);
    window.addEventListener('neko-compact-caption-update', handleCompactCaptionUpdate);
    window.addEventListener('neko-game-window-state-change', handleGameWindowStateChange);
    return () => {
      window.removeEventListener('neko-assistant-turn-start', handleAssistantTurnStart);
      window.removeEventListener('neko-assistant-turn-ending', handleAssistantTurnEnding);
      window.removeEventListener('neko-assistant-turn-end', handleAssistantTurnEnd);
      window.removeEventListener('neko-compact-caption-update', handleCompactCaptionUpdate);
      window.removeEventListener('neko-game-window-state-change', handleGameWindowStateChange);
    };
  }, []);

  // Focus 凝神 indicator: reflect backend enter/exit. The bridge in
  // app-websocket.js translates the `focus_state` ws message into this event.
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

  // Focus 凝神 thinking-dots: show a "…" bubble at the tail of the history while
  // a Focus turn is thinking-on but hasn't emitted visible content yet. Cleared
  // when she starts speaking (backend) or on Focus exit (defensive).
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

  useEffect(() => {
    if (compactMessagePreview?.isAssistant && compactMessagePreview.isStreaming) {
      setCompactAssistantStreamingGap(currentGap => {
        if (!currentGap) {
          return null;
        }
        if (
          !compactMessagePreview.turnId
          || compactMessagePreview.turnId !== currentGap.turnId
        ) {
          return currentGap;
        }
        if (!currentGap.acceptStreaming) {
          return currentGap;
        }
        return null;
      });
    }
  }, [
    compactAssistantStreamingGap?.acceptStreaming,
    compactAssistantStreamingGap?.turnId,
    compactMessagePreview?.isAssistant,
    compactMessagePreview?.isStreaming,
    compactMessagePreview?.messageId,
    compactMessagePreview?.turnId,
  ]);

  useEffect(() => {
    isCompactSurfaceRef.current = isCompactSurface;
  }, [isCompactSurface]);

  useEffect(() => {
    compactSpeechVisibleLengthRef.current = compactSpeechVisibleLength;
  }, [compactSpeechVisibleLength]);

  useEffect(() => {
    if (compactMessagePreview?.isGuide) {
      compactSpeechPreviewIdRef.current = '';
      compactSpeechPreviewTextRef.current = '';
      compactSpeechPreviewTurnIdRef.current = '';
      return;
    }
    if (compactMessagePreview?.isStreaming && compactMessagePreview.isAssistant) {
      compactSpeechPreviewIdRef.current = compactMessagePreview.messageId;
      compactSpeechPreviewTextRef.current = compactMessagePreview.fullText || compactMessagePreview.text || '';
      compactSpeechPreviewTurnIdRef.current = compactMessagePreview.turnId || '';
    } else if (compactSpeechPreviewIdRef.current && (
      compactMessagePreview?.messageId
      && compactSpeechPreviewIdRef.current !== compactMessagePreview.messageId
    )) {
      compactSpeechPreviewIdRef.current = '';
      compactSpeechPreviewTextRef.current = '';
      compactSpeechPreviewTurnIdRef.current = '';
    }
  }, [
    compactMessagePreview?.fullText,
    compactMessagePreview?.isAssistant,
    compactMessagePreview?.isGuide,
    compactMessagePreview?.isStreaming,
    compactMessagePreview?.messageId,
    compactMessagePreview?.text,
    compactMessagePreview?.turnId,
  ]);

  useEffect(() => {
    if (!compactMessagePreview && compactPreservedSpeechActive) {
      return;
    }
    if (compactSpeechFallbackTimerRef.current !== null) {
      window.clearTimeout(compactSpeechFallbackTimerRef.current);
      compactSpeechFallbackTimerRef.current = null;
    }
    // Decouple the input-bar caption from per-bubble identity. The merged-turn
    // preview is re-keyed to the latest streaming bubble's id, so every new
    // bubble changes messageId even though it belongs to the same turn. While
    // we're still inside that turn (same turnStartId), keep the revealed length
    // so the caption continues appending instead of replaying the whole turn;
    // only a genuinely new turn rewinds the reveal to the start. Keyed on the
    // turn anchor rather than a text prefix, so two turns whose text happens to
    // share a prefix can't be mistaken for a continuation.
    const previousRevealTurnId = compactSpeechRevealTurnIdRef.current;
    const nextRevealTurnId = compactPreviewIsStreaming ? (compactMessagePreview?.turnStartId || '') : '';
    const continuesPreviousTurn = nextRevealTurnId.length > 0
      && nextRevealTurnId === previousRevealTurnId;
    const seedVisibleLength = continuesPreviousTurn
      ? Math.min(compactSpeechVisibleLengthRef.current, compactPreviewText.length)
      : 0;
    // When the same turn continues, keep or immediately start the fallback
    // reveal driver so appended text continues without a 700ms idle gap. The
    // playback state is still reset to false so a finished bubble's audio can't
    // snap the appended text to full.
    const sameTurnHasAppendedText = continuesPreviousTurn
      && seedVisibleLength < compactPreviewText.length;
    const keepFallbackReveal = continuesPreviousTurn && (
      compactSpeechFallbackRevealRef.current
      || sameTurnHasAppendedText
    );
    compactSpeechRevealTurnIdRef.current = nextRevealTurnId;

    compactSpeechVisibleLengthRef.current = seedVisibleLength;
    compactSpeechPlaybackStartedRef.current = false;
    compactSpeechFallbackRevealRef.current = keepFallbackReveal;
    compactSpeechRevealCarryRef.current = 0;
    compactSpeechLastFrameTimeRef.current = 0;
    setCompactSpeechVisibleLength(seedVisibleLength);
    setCompactSpeechFallbackRevealActive(keepFallbackReveal);
  }, [compactMessagePreview, compactMessagePreview?.messageId, compactPreservedSpeechActive]);

  useEffect(() => {
    if (!compactPreviewIsStreaming) {
      if (compactSpeechFallbackTimerRef.current !== null) {
        window.clearTimeout(compactSpeechFallbackTimerRef.current);
        compactSpeechFallbackTimerRef.current = null;
      }
      compactSpeechVisibleLengthRef.current = 0;
      compactSpeechPlaybackStartedRef.current = false;
      compactSpeechFallbackRevealRef.current = false;
      compactSpeechRevealCarryRef.current = 0;
      compactSpeechLastFrameTimeRef.current = 0;
      setCompactSpeechVisibleLength(0);
      setCompactSpeechFallbackRevealActive(false);
      return;
    }

    if (!compactMatchedSpeechPlaybackState?.active) {
      return;
    }
    const estimatedAudioTime = getEstimatedSpeechAudioTime(compactMatchedSpeechPlaybackState);
    if (estimatedAudioTime >= compactMatchedSpeechPlaybackState.playbackStartAudioTime) {
      compactSpeechPlaybackStartedRef.current = true;
      if (compactSpeechFallbackTimerRef.current !== null) {
        window.clearTimeout(compactSpeechFallbackTimerRef.current);
        compactSpeechFallbackTimerRef.current = null;
      }
      if (compactSpeechFallbackRevealRef.current) {
        compactSpeechFallbackRevealRef.current = false;
        setCompactSpeechFallbackRevealActive(false);
      }
    }
  }, [compactMatchedSpeechPlaybackState, compactPreviewIsStreaming]);

  useEffect(() => {
    if (compactSpeechFallbackTimerRef.current !== null) {
      window.clearTimeout(compactSpeechFallbackTimerRef.current);
      compactSpeechFallbackTimerRef.current = null;
    }
    if (!compactPreviewIsStreaming || compactPreviewText.length <= 0) {
      return undefined;
    }

    compactSpeechFallbackTimerRef.current = window.setTimeout(() => {
      compactSpeechFallbackTimerRef.current = null;
      const playbackState = speechPlaybackStateRef.current;
      const playbackMatchesPreview = isSpeechPlaybackStateForCompactPreview(
        playbackState,
        compactMessagePreview,
      );
      const playbackHasStarted = !!playbackState?.active
        && playbackMatchesPreview
        && getEstimatedSpeechAudioTime(playbackState) >= playbackState.playbackStartAudioTime;
      if (
        !isCompactSurfaceRef.current
        || compactSpeechPlaybackStartedRef.current
        || playbackHasStarted
        // Bail when the reveal is already being driven or has finished — NOT
        // merely when visibleLength > 0. A same-turn continuation seeds a
        // nonzero prefix that may still be stalled (e.g. the previous bubble was
        // revealed by speech, the appended bubble gets no playback/unavailable
        // signal); the old `> 0` guard left that frozen. Let the timer engage so
        // it reveals the appended text instead.
        || compactSpeechFallbackRevealRef.current
        || compactSpeechVisibleLengthRef.current >= compactPreviewText.length
      ) {
        return;
      }
      compactSpeechFallbackRevealRef.current = true;
      compactSpeechRevealCarryRef.current = 0;
      compactSpeechLastFrameTimeRef.current = 0;
      // Resume from the already-seeded prefix (continuation) rather than rewinding
      // to the first char; only an unseeded first bubble starts at 1.
      compactSpeechVisibleLengthRef.current = Math.max(
        compactSpeechVisibleLengthRef.current,
        Math.min(1, compactPreviewText.length),
      );
      setCompactSpeechVisibleLength(compactSpeechVisibleLengthRef.current);
      setCompactSpeechFallbackRevealActive(true);
    }, COMPACT_SPEECH_FALLBACK_REVEAL_DELAY_MS);

    return () => {
      if (compactSpeechFallbackTimerRef.current !== null) {
        window.clearTimeout(compactSpeechFallbackTimerRef.current);
        compactSpeechFallbackTimerRef.current = null;
      }
    };
  }, [compactMessagePreview, compactPreviewIsStreaming, compactPreviewText.length]);

  useEffect(() => {
    function handleAssistantSpeechUnavailable(event: Event) {
      if (!isCompactSurfaceRef.current || !compactPreviewIsStreaming || !compactMessagePreview?.isAssistant) {
        return;
      }
      const detail = (event as CustomEvent).detail as Record<string, unknown> | undefined;
      const eventTurnId = detail?.turnId ? String(detail.turnId) : '';
      if (eventTurnId && compactMessagePreview.turnId && eventTurnId !== compactMessagePreview.turnId) {
        return;
      }
      compactSpeechFallbackRevealRef.current = true;
      compactSpeechRevealCarryRef.current = 0;
      compactSpeechLastFrameTimeRef.current = 0;
      setCompactSpeechFallbackRevealActive(true);
    }

    window.addEventListener('neko-assistant-speech-unavailable', handleAssistantSpeechUnavailable);
    return () => {
      window.removeEventListener('neko-assistant-speech-unavailable', handleAssistantSpeechUnavailable);
    };
  }, [compactMessagePreview, compactPreviewIsStreaming]);

  useEffect(() => {
    if (compactSpeechAnimationFrameRef.current !== null) {
      window.cancelAnimationFrame(compactSpeechAnimationFrameRef.current);
      compactSpeechAnimationFrameRef.current = null;
    }
    compactSpeechRevealCarryRef.current = 0;
    compactSpeechLastFrameTimeRef.current = 0;

    if (!compactPreviewIsStreaming) {
      return;
    }

    const tick = (frameTime: number) => {
      const playbackState = isSpeechPlaybackStateForCompactPreview(
        speechPlaybackStateRef.current,
        compactMessagePreview,
      ) ? speechPlaybackStateRef.current : null;
      const fallbackReveal = compactSpeechFallbackRevealRef.current;
      const shouldContinueAfterSpeech = (compactSpeechPlaybackStartedRef.current || fallbackReveal)
        && compactSpeechVisibleLengthRef.current < compactPreviewText.length;
      if (!playbackState?.active && compactSpeechPlaybackStartedRef.current && !fallbackReveal) {
        if (compactSpeechVisibleLengthRef.current < compactPreviewText.length) {
          compactSpeechVisibleLengthRef.current = compactPreviewText.length;
          setCompactSpeechVisibleLength(compactPreviewText.length);
        }
        compactSpeechAnimationFrameRef.current = null;
        return;
      }
      if (!playbackState?.active && !shouldContinueAfterSpeech) {
        compactSpeechAnimationFrameRef.current = null;
        return;
      }
      const audioDuration = playbackState
        ? playbackState.playbackEndAudioTime - playbackState.playbackStartAudioTime
        : 0;
      if (compactPreviewText.length <= 0) {
        compactSpeechAnimationFrameRef.current = window.requestAnimationFrame(tick);
        return;
      }
      const estimatedAudioTime = playbackState ? getEstimatedSpeechAudioTime(playbackState) : 0;
      const speechHasStarted = !!playbackState?.active
        && estimatedAudioTime >= playbackState.playbackStartAudioTime;
      if (!speechHasStarted && !shouldContinueAfterSpeech) {
        compactSpeechAnimationFrameRef.current = window.requestAnimationFrame(tick);
        return;
      }
      if (speechHasStarted) {
        compactSpeechPlaybackStartedRef.current = true;
      }

      if (compactSpeechLastFrameTimeRef.current <= 0) {
        compactSpeechLastFrameTimeRef.current = frameTime;
      }
      const deltaSeconds = Math.max(0, (frameTime - compactSpeechLastFrameTimeRef.current) / 1000);
      compactSpeechLastFrameTimeRef.current = frameTime;

      const charsPerSecond = playbackState?.active && audioDuration > 0.05
        ? compactPreviewText.length / getCompactSpeechRevealDuration(compactPreviewText.length, audioDuration)
        : COMPACT_SPEECH_REVEAL_MAX_CHARS_PER_SECOND;
      compactSpeechRevealCarryRef.current += charsPerSecond * deltaSeconds;
      const step = Math.floor(compactSpeechRevealCarryRef.current);
      if (step > 0) {
        compactSpeechRevealCarryRef.current -= step;
        const nextLength = Math.min(compactPreviewText.length, compactSpeechVisibleLengthRef.current + step);
        if (nextLength > compactSpeechVisibleLengthRef.current) {
          compactSpeechVisibleLengthRef.current = nextLength;
          setCompactSpeechVisibleLength(nextLength);
        }
      }

      compactSpeechAnimationFrameRef.current = window.requestAnimationFrame(tick);
    };

    compactSpeechAnimationFrameRef.current = window.requestAnimationFrame(tick);
    return () => {
      if (compactSpeechAnimationFrameRef.current !== null) {
        window.cancelAnimationFrame(compactSpeechAnimationFrameRef.current);
        compactSpeechAnimationFrameRef.current = null;
      }
    };
  }, [
    compactMessagePreview,
    compactPreviewIsStreaming,
    compactPreviewText.length,
    compactPreviewSpeechDuration,
    compactSpeechFallbackRevealActive,
  ]);

  useEffect(() => {
    const readState = (value: unknown): SpeechPlaybackState | null => {
      if (!value || typeof value !== 'object') {
        return null;
      }
      const state = value as Record<string, unknown>;
      const audioContextTime = Number(state.audioContextTime);
      const playbackStartAudioTime = Number(state.playbackStartAudioTime);
      const playbackEndAudioTime = Number(state.playbackEndAudioTime);
      return {
        active: !!state.active,
        turnId: state.turnId ? String(state.turnId) : null,
        playbackTurnId: state.playbackTurnId ? String(state.playbackTurnId) : null,
        speechId: state.speechId ? String(state.speechId) : null,
        audioContextTime: Number.isFinite(audioContextTime) ? audioContextTime : 0,
        playbackStartAudioTime: Number.isFinite(playbackStartAudioTime) ? playbackStartAudioTime : 0,
        playbackEndAudioTime: Number.isFinite(playbackEndAudioTime) ? playbackEndAudioTime : 0,
        updatedAt: typeof state.updatedAt === 'number' ? state.updatedAt : Date.now(),
      };
    };

    const applySpeechPlaybackState = (nextState: SpeechPlaybackState | null) => {
      if (!nextState) return;
      speechPlaybackStateRef.current = nextState;
      if (isCompactSurfaceRef.current) {
        setSpeechPlaybackState(nextState);
      }
    };

    const existingState = readState((window as Window & { NekoSpeechPlaybackState?: unknown }).NekoSpeechPlaybackState);
    if (existingState) {
      applySpeechPlaybackState(existingState);
    } else {
      try {
        applySpeechPlaybackState(readState(JSON.parse(localStorage.getItem(SPEECH_PLAYBACK_STATE_STORAGE_KEY) || 'null')));
      } catch (_) {
        // Ignore corrupt cross-window playback state snapshots.
      }
    }

    const handleSpeechPlaybackState = (event: Event) => {
      const nextState = readState((event as CustomEvent).detail);
      applySpeechPlaybackState(nextState);
    };
    const handleStoragePlaybackState = (event: StorageEvent) => {
      if (event.key !== SPEECH_PLAYBACK_STATE_STORAGE_KEY) return;
      try {
        const nextState = readState(JSON.parse(event.newValue || 'null'));
        applySpeechPlaybackState(nextState);
      } catch (_) {
        // Ignore corrupt cross-window playback state snapshots.
      }
    };
    let speechPlaybackChannel: BroadcastChannel | null = null;
    if (typeof BroadcastChannel !== 'undefined') {
      try {
        speechPlaybackChannel = new BroadcastChannel(SPEECH_PLAYBACK_CHANNEL_NAME);
        speechPlaybackChannel.addEventListener('message', (event) => {
          const nextState = readState(event.data);
          applySpeechPlaybackState(nextState);
        });
      } catch (_) {
        speechPlaybackChannel = null;
      }
    }
    window.addEventListener('neko-speech-playback-state', handleSpeechPlaybackState);
    window.addEventListener('storage', handleStoragePlaybackState);
    return () => {
      window.removeEventListener('neko-speech-playback-state', handleSpeechPlaybackState);
      window.removeEventListener('storage', handleStoragePlaybackState);
      speechPlaybackChannel?.close();
    };
  }, []);

  useEffect(() => {
    const textNode = compactPreviewTextRef.current;
    if (!textNode) return;
    if (!isCompactSurface || !compactPreviewAllowsScroll) {
      textNode.scrollLeft = 0;
      return;
    }
    textNode.scrollLeft = textNode.scrollWidth;
  }, [compactPreviewAllowsScroll, compactPreviewDisplayText, isCompactSurface]);

  const handleCompactPreviewWheel = useCallback((event: ReactWheelEvent<HTMLSpanElement>) => {
    const textNode = event.currentTarget;
    const maxScrollLeft = Math.max(0, textNode.scrollWidth - textNode.clientWidth);
    if (maxScrollLeft <= 0) return;

    const delta = Math.abs(event.deltaX) > Math.abs(event.deltaY)
      ? event.deltaX
      : event.deltaY;
    if (delta === 0) return;

    event.preventDefault();
    event.stopPropagation();
    textNode.scrollLeft = Math.max(0, Math.min(maxScrollLeft, textNode.scrollLeft + delta));
  }, []);

  useEffect(() => {
    if (!isCompactSurface) return;
    if (effectiveCompactChatState !== 'input') return;
    if (composerDisabled) return;
    const inputNode = compactInputRef.current;
    if (!inputNode) return;
    if (document.activeElement === inputNode) return;
    inputNode.focus();
    const selectionEnd = inputNode.value.length;
    inputNode.setSelectionRange(selectionEnd, selectionEnd);
  }, [composerDisabled, effectiveCompactChatState, isCompactSurface]);

  useLayoutEffect(() => {
    if (!isCompactSurface) {
      compactToolRowLayoutDeadlineRef.current = null;
      return;
    }

    const appShellNode = appShellRef.current;
    const shellNode = compactInputShellRef.current;
    const layerNode = compactChoiceLayerRef.current;
    const visitNode = compactVisitLayerRef.current;
    if (!appShellNode || !shellNode) return;

    const gap = 10;
    const viewportInset = 8;
    let offset = 0;
    let frameId: number | null = null;
    let rowLayoutTimer: number | null = null;
    let pendingDesktopLayout: DesktopCompactChoicePlacementLayout | undefined;
    let previousGeometry = '';

    const getDesktopLayout = () => (window as typeof window & {
      __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
    }).__nekoDesktopCompactLayout;

    const updatePlacement = (desktopLayout = getDesktopLayout()) => {
      const shellRect = shellNode.getBoundingClientRect();
      const surface = desktopLayout?.surface;
      const workArea = desktopLayout?.workArea;
      const windowBounds = desktopLayout?.windowBounds;
      const windowY = Number(windowBounds?.y);
      const workAreaY = Number(workArea?.y);
      const workAreaHeight = Number(workArea?.height);
      const desktopViewport = Number.isFinite(windowY) && Number.isFinite(workAreaY)
        && Number.isFinite(workAreaHeight) && workAreaHeight > 0;
      const visualViewport = window.visualViewport;
      const viewportTop = desktopViewport ? workAreaY - windowY : visualViewport?.offsetTop ?? 0;
      const viewportBottom = viewportTop + (desktopViewport
        ? workAreaHeight
        : visualViewport?.height ?? window.innerHeight);

      const row = compactInputToolFanRef.current;
      const rowRect = compactInputToolFanOpen ? row?.getBoundingClientRect() : null;
      const rowHeight = rowRect?.height
        ? Math.max(0, rowRect.bottom - shellRect.bottom)
        : 0;
      const choiceOpen = compactChoiceLayerOpen && !!layerNode;
      const choiceHeight = choiceOpen ? Math.min(240, layerNode.scrollHeight) : 0;
      const reserve = Math.ceil(rowHeight + (choiceOpen ? gap + choiceHeight : 0));

      // The shell's rect already contains the last web translation. Recover
      // the original anchor so measuring again never compounds the offset.
      const anchoredTop = shellRect.top - offset;
      const desktopHeight = surface?.height;
      const height = shellRect.height || (
        desktopViewport && typeof desktopHeight === 'number' && Number.isFinite(desktopHeight) && desktopHeight > 0
          ? desktopHeight
          : 0
      );
      // Row-aware hosts can move the window from the reserve alone. Older hosts
      // need the row geometry immediately, and a missed relayout must not hide it indefinitely.
      const needsRowLayout = desktopLayout?.compactToolLayout === 'row' && (
        desktopViewport && rowRect && rowHeight > 0
        && height + rowHeight + 2 * viewportInset <= workAreaHeight
        && rowRect.bottom > Math.min(viewportBottom, window.innerHeight) + 1
      );
      const now = performance.now();
      if (needsRowLayout) {
        compactToolRowLayoutDeadlineRef.current ??= now + COMPACT_TOOL_ROW_LAYOUT_WAIT_MS;
      } else {
        compactToolRowLayoutDeadlineRef.current = null;
      }
      const waitMs = (compactToolRowLayoutDeadlineRef.current ?? now) - now;
      const rowAwaitingLayout = waitMs > 0;
      row?.toggleAttribute('data-compact-tool-row-awaiting-layout', rowAwaitingLayout);
      if (rowAwaitingLayout && rowLayoutTimer === null) {
        rowLayoutTimer = window.setTimeout(() => {
          rowLayoutTimer = null;
          updatePlacement();
        }, Math.ceil(waitMs));
      } else if (!rowAwaitingLayout && rowLayoutTimer !== null) {
        window.clearTimeout(rowLayoutTimer);
        rowLayoutTimer = null;
      }
      const minTop = viewportTop + viewportInset;
      const maxTop = Math.max(minTop, viewportBottom - viewportInset - height - reserve);
      const nextOffset = reserve && !desktopViewport && height > 0
        ? Math.round(Math.max(minTop, Math.min(anchoredTop, maxTop)) - anchoredTop)
        : 0;

      // The desktop host applies its own work-area correction and can notify
      // before the shell has received the corresponding CSS coordinates.
      const top = desktopViewport && typeof surface?.top === 'number' && Number.isFinite(surface.top)
        ? surface.top : anchoredTop + nextOffset;
      const left = desktopViewport && typeof surface?.left === 'number' && Number.isFinite(surface.left)
        ? surface.left : shellRect.left;
      const width = desktopViewport && typeof surface?.width === 'number' && Number.isFinite(surface.width) && surface.width > 0
        ? surface.width : shellRect.width;
      const choiceTop = top + height + rowHeight + gap;
      const available = Math.max(0, Math.floor(viewportBottom - viewportInset - choiceTop));
      const geometry = [reserve, nextOffset, left, top, width, height, choiceTop, available, rowAwaitingLayout].join(':');
      if (geometry === previousGeometry) return;
      previousGeometry = geometry;
      offset = nextOffset;
      shellNode.dataset.compactBelowStackHeight = String(reserve);
      appShellNode.style.setProperty('--compact-below-stack-offset', `${nextOffset}px`);
      visitNode?.style.setProperty('--compact-below-stack-offset', `${nextOffset}px`);

      if (choiceOpen) {
        layerNode.style.setProperty('--compact-choice-surface-left', `${left}px`);
        layerNode.style.setProperty('--compact-choice-surface-top', `${top}px`);
        layerNode.style.setProperty('--compact-choice-surface-width', `${Math.max(1, width)}px`);
        layerNode.style.setProperty('--compact-choice-surface-height', `${Math.max(1, height)}px`);
        layerNode.style.setProperty('--compact-choice-stack-top', `${choiceTop}px`);
        layerNode.style.setProperty('--compact-choice-available-block-size', `${available}px`);
      }
      window.dispatchEvent(new Event('neko:compact-below-stack-layout-change'));
    };

    const schedulePlacementUpdate = () => {
      if (frameId !== null) return;
      frameId = window.requestAnimationFrame(() => {
        frameId = null;
        const desktopLayout = pendingDesktopLayout;
        pendingDesktopLayout = undefined;
        updatePlacement(desktopLayout);
      });
    };
    const handleDesktopCompactLayoutChange = (event: Event) => {
      const layout = event instanceof CustomEvent ? event.detail : null;
      pendingDesktopLayout = layout && typeof layout === 'object' ? layout : undefined;
      updatePlacement(pendingDesktopLayout);
      schedulePlacementUpdate();
    };

    updatePlacement();
    const visualViewport = window.visualViewport;
    window.addEventListener('resize', schedulePlacementUpdate);
    window.addEventListener('neko:compact-surface-layout-change', schedulePlacementUpdate);
    window.addEventListener('neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange);
    visualViewport?.addEventListener('resize', schedulePlacementUpdate);
    visualViewport?.addEventListener('scroll', schedulePlacementUpdate);

    const observer = typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(schedulePlacementUpdate)
      : null;
    observer?.observe(shellNode);
    const rowNode = compactInputToolFanRef.current;
    if (rowNode && compactInputToolFanOpen) observer?.observe(rowNode);
    if (layerNode && compactChoiceLayerOpen) {
      observer?.observe(layerNode);
      for (const content of layerNode.children) observer?.observe(content);
    }

    return () => {
      if (frameId !== null) window.cancelAnimationFrame(frameId);
      if (rowLayoutTimer !== null) window.clearTimeout(rowLayoutTimer);
      window.removeEventListener('resize', schedulePlacementUpdate);
      window.removeEventListener('neko:compact-surface-layout-change', schedulePlacementUpdate);
      window.removeEventListener('neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange);
      visualViewport?.removeEventListener('resize', schedulePlacementUpdate);
      visualViewport?.removeEventListener('scroll', schedulePlacementUpdate);
      observer?.disconnect();
      appShellNode.style.removeProperty('--compact-below-stack-offset');
      visitNode?.style.removeProperty('--compact-below-stack-offset');
      delete shellNode.dataset.compactBelowStackHeight;
      rowNode?.removeAttribute('data-compact-tool-row-awaiting-layout');
    };
  }, [compactChoiceLayerOpen, compactInputToolFanOpen, galgameOptions.length, galgameOptionsLoading, isCompactSurface, choicePrompt, visitBarVisible]);

  const requestCompactChatState = useCallback((nextState: CompactChatState) => {
    if (!isCompactSurface) return;
    if (nextState === 'input' && compactTextEntryLocked) return;
    if (!isCompactChatStateControlled) {
      setUncontrolledCompactChatState(nextState);
    }
    onCompactChatStateChange?.(nextState);
  }, [compactTextEntryLocked, isCompactSurface, isCompactChatStateControlled, onCompactChatStateChange]);

  useEffect(() => {
    if (!isCompactSurface || !visitBarVisible) return;

    const layerNode = compactVisitLayerRef.current;
    if (!layerNode) return;

    // 坐标直接继承 documentElement 上与聊天框相同的实时 CSS 变量。
    // 不再把位置复制到 Portal 的内联变量并延迟到下一帧，否则连续拖拽时会明显落后。
    const syncVisitLayerReservedBlockSize = () => {
      const nextLayerNode = compactVisitLayerRef.current;
      if (!nextLayerNode) return;
      const visitLayerHeight = Math.max(nextLayerNode.getBoundingClientRect().height, nextLayerNode.scrollHeight);
      document.documentElement.style.setProperty(
        '--compact-visit-layer-reserved-block-size',
        `${Math.ceil(visitLayerHeight) + 22}px`,
      );
    };

    syncVisitLayerReservedBlockSize();

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(syncVisitLayerReservedBlockSize);
      observer.observe(layerNode);
    }

    return () => {
      observer?.disconnect();
      document.documentElement.style.removeProperty('--compact-visit-layer-reserved-block-size');
    };
  }, [isCompactSurface, visitBarVisible]);

  const applyCompactSurfaceResizeWidthVar = useCallback((width: number | null) => {
    const shell = compactInputShellRef.current;
    if (isDesktopCompactSurfaceLayoutActive()) {
      document.documentElement.style.removeProperty('--compact-surface-resize-width');
      shell?.style.removeProperty('--compact-surface-resize-width');
      return;
    }
    if (width === null) {
      document.documentElement.style.removeProperty('--compact-surface-resize-width');
      shell?.style.removeProperty('--compact-surface-resize-width');
      return;
    }
    const value = `${getClampedCompactSurfaceResizeWidth(width)}px`;
    document.documentElement.style.setProperty('--compact-surface-resize-width', value);
    shell?.style.setProperty('--compact-surface-resize-width', value);
  }, [getClampedCompactSurfaceResizeWidth]);

  const dispatchCompactSurfaceResizeRequest = useCallback((
    side: CompactSurfaceResizeSide,
    width: number,
    phase: 'start' | 'move' | 'end',
    options?: { keepCarrier?: boolean },
  ) => {
    const resizeState = compactSurfaceResizeStateRef.current;
    const screenRect = resizeState ? {
      left: side === 'left' ? resizeState.anchorRightScreen - width : resizeState.anchorLeftScreen,
      top: resizeState.anchorTopScreen,
      width,
      height: resizeState.surfaceHeight,
      right: side === 'left' ? resizeState.anchorRightScreen : resizeState.anchorLeftScreen + width,
      bottom: resizeState.anchorTopScreen + resizeState.surfaceHeight,
    } : undefined;
    window.dispatchEvent(new CustomEvent('neko:compact-surface-resize-request', {
      detail: { side, width, phase, screenRect, keepCarrier: options?.keepCarrier === true },
    }));
  }, []);

  const finishCompactSurfaceResize = useCallback((event?: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactSurfaceResizeStateRef.current;
    if (!resizeState) return;
    if (event && resizeState.pointerId !== event.pointerId) return;
    dispatchCompactSurfaceResizeRequest(resizeState.side, resizeState.lastWidth, 'end', {
      keepCarrier: resizeState.limitStalled,
    });
    applyCompactSurfaceResizeWidthVar(null);
    setCompactSurfaceResizeWidth(null);
    const captureTarget = resizeState.captureTarget;
    if (captureTarget && typeof captureTarget.releasePointerCapture === 'function') {
      try {
        if (captureTarget.hasPointerCapture?.(resizeState.pointerId)) {
          captureTarget.releasePointerCapture(resizeState.pointerId);
        }
      } catch (_) {}
    }
    compactSurfaceResizeStateRef.current = null;
  }, [applyCompactSurfaceResizeWidthVar, dispatchCompactSurfaceResizeRequest]);

  const handleCompactSurfaceResizePointerDown = useCallback((
    side: CompactSurfaceResizeSide,
    event: ReactPointerEvent<HTMLDivElement>,
  ) => {
    if (!isCompactSurface) return;
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const startWidth = getCurrentCompactSurfaceWidth();
    const frameRect = getCurrentCompactSurfaceFrameRect();
    const shellRect = compactInputShellRef.current?.getBoundingClientRect();
    const desktopLayout = (window as typeof window & {
      __nekoDesktopCompactLayout?: {
        surfaceScreenRect?: {
          left?: number;
          top?: number;
          width?: number;
          height?: number;
          right?: number;
        };
      };
    }).__nekoDesktopCompactLayout;
    const desktopSurface = desktopLayout?.surfaceScreenRect;
    const anchorLeftScreen = frameRect
      ? window.screenX + frameRect.left
      : (
        Number.isFinite(desktopSurface?.left)
          ? Number(desktopSurface?.left)
          : (shellRect ? window.screenX + shellRect.left : 0)
      );
    const anchorRightScreen = frameRect
      ? anchorLeftScreen + startWidth
      : (
        Number.isFinite(desktopSurface?.right)
          ? Number(desktopSurface?.right)
          : anchorLeftScreen + startWidth
      );
    const anchorTopScreen = frameRect
      ? window.screenY + frameRect.top
      : (
        Number.isFinite(desktopSurface?.top)
          ? Number(desktopSurface?.top)
          : (shellRect ? window.screenY + shellRect.top : 0)
      );
    const surfaceHeight = frameRect
      ? Math.max(1, frameRect.height)
      : (
        Number.isFinite(desktopSurface?.height) && Number(desktopSurface?.height) > 0
          ? Number(desktopSurface?.height)
          : Math.max(1, shellRect?.height ?? 58)
      );
    compactSurfaceResizeStateRef.current = {
      pointerId: event.pointerId,
      side,
      startPointerX: getCompactSurfaceResizePointerX(event),
      startWidth,
      lastWidth: startWidth,
      limitStalled: false,
      anchorLeftScreen,
      anchorRightScreen,
      anchorTopScreen,
      surfaceHeight,
      captureTarget: event.currentTarget,
    };
    applyCompactSurfaceResizeWidthVar(startWidth);
    if (!isDesktopCompactSurfaceLayoutActive()) {
      setCompactSurfaceResizeWidth(startWidth);
    }
    dispatchCompactSurfaceResizeRequest(side, startWidth, 'start');
    try {
      event.currentTarget.setPointerCapture?.(event.pointerId);
    } catch (_) {}
  }, [
    applyCompactSurfaceResizeWidthVar,
    dispatchCompactSurfaceResizeRequest,
    getCurrentCompactSurfaceFrameRect,
    getCurrentCompactSurfaceWidth,
    isCompactSurface,
  ]);

  const handleCompactSurfaceResizePointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactSurfaceResizeStateRef.current;
    if (!resizeState || resizeState.pointerId !== event.pointerId) return;
    event.preventDefault();
    event.stopPropagation();
    const pointerX = getCompactSurfaceResizePointerX(event);
    const deltaX = pointerX - resizeState.startPointerX;
    const signedDelta = resizeState.side === 'right' ? deltaX : -deltaX;
    const rawWidth = resizeState.startWidth + signedDelta;
    const nextWidth = getClampedCompactSurfaceResizeWidthForSide(
      resizeState.side,
      rawWidth,
      resizeState,
    );
    const hitLimit = nextWidth !== Math.round(rawWidth);
    if (nextWidth === resizeState.lastWidth) {
      if (hitLimit) {
        resizeState.startPointerX = pointerX;
        resizeState.startWidth = nextWidth;
        resizeState.limitStalled = true;
      }
      return;
    }
    resizeState.limitStalled = hitLimit;
    resizeState.lastWidth = nextWidth;
    if (hitLimit) {
      resizeState.startPointerX = pointerX;
      resizeState.startWidth = nextWidth;
    }
    applyCompactSurfaceResizeWidthVar(nextWidth);
    if (!isDesktopCompactSurfaceLayoutActive()) {
      setCompactSurfaceResizeWidth(nextWidth);
    }
    dispatchCompactSurfaceResizeRequest(resizeState.side, nextWidth, 'move');
  }, [applyCompactSurfaceResizeWidthVar, dispatchCompactSurfaceResizeRequest, getClampedCompactSurfaceResizeWidthForSide]);

  const handleCompactSurfaceResizePointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    finishCompactSurfaceResize(event);
  }, [finishCompactSurfaceResize]);

  const handleCompactSurfaceResizePointerCancel = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    finishCompactSurfaceResize(event);
  }, [finishCompactSurfaceResize]);

  const getCompactHistorySlotMaxHeight = useCallback(() => {
    const base = getCompactHistoryViewportBase();
    // 上限只受「屏幕可用高度」约束（去掉对话条宽度挂钩那条）；panel 里 scroll 上方有 bar、下方有 controls，
    // 先扣掉这部分非滚动 chrome，scroll 区才不会吃满 anchor 把 controls / 底部气泡顶出可视/可点区。
    const anchorMax = base * COMPACT_HISTORY_SLOT_MAX_VIEWPORT_RATIO;
    return Math.round(Math.max(
      COMPACT_HISTORY_SLOT_MIN_HEIGHT,
      anchorMax - COMPACT_HISTORY_SLOT_CHROME_RESERVE,
    ));
  }, []);

  const getClampedCompactHistorySlotHeight = useCallback((height: number) => (
    Math.round(Math.max(
      COMPACT_HISTORY_SLOT_MIN_HEIGHT,
      Math.min(height, getCompactHistorySlotMaxHeight()),
    ))
  ), [getCompactHistorySlotMaxHeight]);

  // 用户未拖动过时（slot 为 null），起拖高度取 styles.css 默认公式值（width*1.18 / 63%），
  // 保证拖动第一帧从当前可见高度连续起步、不跳变。
  const getCompactHistoryStartHeight = useCallback(() => {
    // 起拖基准必须是「当前可见高度」（按当前约束 clamp 后）。存量高度可能来自更大屏 / 更宽 surface，
    // 此时面板已被钳到 max、若用 stale 大值做基准，向下拖会出现「先拖一段没反应」的死区。
    if (compactHistorySlotHeight !== null) {
      return getClampedCompactHistorySlotHeight(compactHistorySlotHeight);
    }
    const surfaceWidth = getCurrentCompactSurfaceWidth();
    const base = getCompactHistoryViewportBase();
    return getClampedCompactHistorySlotHeight(Math.round(Math.min(
      surfaceWidth * COMPACT_HISTORY_SLOT_DEFAULT_WIDTH_RATIO,
      base * COMPACT_HISTORY_SLOT_DEFAULT_VIEWPORT_RATIO,
    )));
  }, [compactHistorySlotHeight, getClampedCompactHistorySlotHeight, getCurrentCompactSurfaceWidth]);

  const applyCompactHistorySlotHeightVar = useCallback((height: number | null) => {
    if (typeof document === 'undefined') return;
    // 内容布局高度锚定在「最大高度」上（scroll-content min-height 用它），缩小 slot 只裁剪可视窗口、
    // 不再让内容随 slot 收缩 reflow。max 只挂屏幕/工作区高度，会随视口变化，故每次 apply 一并刷新。
    document.documentElement.style.setProperty(
      '--compact-history-slot-max-height',
      `${getCompactHistorySlotMaxHeight()}px`,
    );
    if (height === null) {
      document.documentElement.style.removeProperty('--compact-history-slot-height');
    } else {
      document.documentElement.style.setProperty(
        '--compact-history-slot-height',
        `${getClampedCompactHistorySlotHeight(height)}px`,
      );
    }
    // CSS 变量变更不会自己通知宿主；让宿主重算 history 命中 rect / Electron 窗口 bounds / 鼠标穿透区。
    // 同时通知 panel：slot/max 已变，按 autoScrollToBottom 把可视窗口重新锚定到下端（卷帘从上往下收）。
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    }
  }, [getClampedCompactHistorySlotHeight, getCompactHistorySlotMaxHeight]);

  const dispatchCompactHistoryResizeRequest = useCallback((phase: 'start' | 'end' | 'cancel', options?: { keepCarrier?: boolean }) => {
    if (typeof window === 'undefined') return;
    window.dispatchEvent(new CustomEvent('neko:compact-history-resize-request', {
      detail: { phase, keepCarrier: options?.keepCarrier === true },
    }));
  }, []);

  const releaseCompactHistoryResizeCapture = useCallback((resizeState: CompactHistoryResizeState) => {
    const captureTarget = resizeState.captureTarget;
    if (captureTarget && typeof captureTarget.releasePointerCapture === 'function') {
      try {
        if (captureTarget.hasPointerCapture?.(resizeState.pointerId)) {
          captureTarget.releasePointerCapture(resizeState.pointerId);
        }
      } catch (_) {}
    }
  }, []);

  const cancelCompactHistoryResize = useCallback(() => {
    const resizeState = compactHistoryResizeStateRef.current;
    if (!resizeState) return;
    releaseCompactHistoryResizeCapture(resizeState);
    if (resizeState.heightChanged) {
      setCompactHistorySlotHeight(resizeState.startedSlotHeight);
      applyCompactHistorySlotHeightVar(resizeState.startedSlotHeight);
    }
    compactHistoryResizeStateRef.current = null;
    setCompactHistoryResizeActive(false);
    setCompactHistoryResizeContentLocked(false);
    dispatchCompactHistoryResizeRequest('cancel', { keepCarrier: resizeState.limitStalled });
  }, [applyCompactHistorySlotHeightVar, dispatchCompactHistoryResizeRequest, releaseCompactHistoryResizeCapture]);

  const finishCompactHistoryResize = useCallback((event?: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactHistoryResizeStateRef.current;
    if (!resizeState) return;
    if (event && resizeState.pointerId !== event.pointerId) return;
    const phase = event && event.type === 'pointercancel' ? 'cancel' : 'end';
    // 只在真正拖动过才落库：纯点击不该把响应式默认高度锁成固定像素值（否则之后视口/宽度变化不再响应）。
    if (phase !== 'cancel' && resizeState.heightChanged && resizeState.lastHeight !== resizeState.initialHeight) {
      persistCompactHistorySlotHeight(resizeState.lastHeight);
      setCompactHistorySlotHeight(resizeState.lastHeight);
    } else if (resizeState.heightChanged) {
      setCompactHistorySlotHeight(resizeState.startedSlotHeight);
      applyCompactHistorySlotHeightVar(resizeState.startedSlotHeight);
    }
    releaseCompactHistoryResizeCapture(resizeState);
    compactHistoryResizeStateRef.current = null;
    setCompactHistoryResizeActive(false);
    setCompactHistoryResizeContentLocked(false);
    dispatchCompactHistoryResizeRequest(phase, { keepCarrier: resizeState.limitStalled });
  }, [applyCompactHistorySlotHeightVar, dispatchCompactHistoryResizeRequest, releaseCompactHistoryResizeCapture]);

  const handleCompactHistoryResizePointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (!isCompactSurface) return;
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const startHeight = getCompactHistoryStartHeight();
    compactHistoryResizeStateRef.current = {
      pointerId: event.pointerId,
      startPointerY: getCompactHistoryResizePointerY(event),
      startHeight,
      initialHeight: startHeight,
      lastHeight: getClampedCompactHistorySlotHeight(startHeight),
      startedSlotHeight: compactHistorySlotHeight,
      heightChanged: false,
      limitStalled: false,
      captureTarget: event.currentTarget,
    };
    setCompactHistoryResizeActive(true);
    setCompactHistoryResizeContentLocked(false);
    dispatchCompactHistoryResizeRequest('start');
    try {
      event.currentTarget.setPointerCapture?.(event.pointerId);
    } catch (_) {}
  }, [compactHistorySlotHeight, dispatchCompactHistoryResizeRequest, getClampedCompactHistorySlotHeight, getCompactHistoryStartHeight, isCompactSurface]);

  const handleCompactHistoryResizePointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactHistoryResizeStateRef.current;
    if (!resizeState || resizeState.pointerId !== event.pointerId) return;
    event.preventDefault();
    event.stopPropagation();
    // bar 在堆砌区顶部：上拖（deltaY < 0）增高，下拖减高。
    const pointerY = getCompactHistoryResizePointerY(event);
    const deltaY = pointerY - resizeState.startPointerY;
    const rawHeight = resizeState.startHeight - deltaY;
    const maxHeight = getCompactHistorySlotMaxHeight();
    const nextHeight = getClampedCompactHistorySlotHeight(rawHeight);
    const hitLimit = rawHeight < COMPACT_HISTORY_SLOT_MIN_HEIGHT || rawHeight > maxHeight;
    if (nextHeight === resizeState.lastHeight) {
      if (hitLimit) {
        resizeState.startPointerY = pointerY;
        resizeState.startHeight = nextHeight;
        resizeState.limitStalled = true;
      }
      return;
    }
    resizeState.heightChanged = true;
    resizeState.limitStalled = hitLimit;
    resizeState.lastHeight = nextHeight;
    setCompactHistoryResizeContentLocked(true);
    if (hitLimit) {
      resizeState.startPointerY = pointerY;
      resizeState.startHeight = nextHeight;
    }
    setCompactHistorySlotHeight(nextHeight);
    applyCompactHistorySlotHeightVar(nextHeight);
  }, [applyCompactHistorySlotHeightVar, getClampedCompactHistorySlotHeight, getCompactHistorySlotMaxHeight]);

  const handleCompactHistoryResizePointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    finishCompactHistoryResize(event);
  }, [finishCompactHistoryResize]);

  const handleCompactHistoryResizePointerCancel = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    finishCompactHistoryResize(event);
  }, [finishCompactHistoryResize]);

  useEffect(() => {
    if (isCompactSurface && compactExportHistoryMounted) return;
    cancelCompactHistoryResize();
  }, [cancelCompactHistoryResize, compactExportHistoryMounted, isCompactSurface]);

  useEffect(() => () => {
    cancelCompactHistoryResize();
  }, [cancelCompactHistoryResize]);

  // 把已存/恢复的高度写进 CSS 变量（覆盖默认公式）；slot 为 null 时清掉、回落默认。
  useEffect(() => {
    if (!isCompactSurface) return;
    applyCompactHistorySlotHeightVar(compactHistorySlotHeight);
  }, [applyCompactHistorySlotHeightVar, compactHistorySlotHeight, isCompactSurface]);

  // 视口 / 工作区 / compact surface 宽度变化后，按新约束重写 CSS 变量（用新 max clamp 显示高度）。
  // 刻意不改 state、不覆盖 storage：存量 raw 值保留，换屏 / 改宽再放大时能恢复；起拖死区另由
  // getCompactHistoryStartHeight 对基准 clamp 解决。
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const reapplySlotHeight = () => applyCompactHistorySlotHeightVar(compactHistorySlotHeight);
    window.addEventListener('resize', reapplySlotHeight);
    window.addEventListener('neko:desktop-compact-layout-change', reapplySlotHeight);
    window.addEventListener('neko:compact-surface-resize-width-change', reapplySlotHeight);
    return () => {
      window.removeEventListener('resize', reapplySlotHeight);
      window.removeEventListener('neko:desktop-compact-layout-change', reapplySlotHeight);
      window.removeEventListener('neko:compact-surface-resize-width-change', reapplySlotHeight);
    };
  }, [applyCompactHistorySlotHeightVar, compactHistorySlotHeight, isCompactSurface]);

  useEffect(() => {
    if (!isCompactSurface || compactSurfaceEffectiveWidth === null) {
      applyCompactSurfaceResizeWidthVar(null);
      return;
    }
    applyCompactSurfaceResizeWidthVar(compactSurfaceEffectiveWidth);
    window.dispatchEvent(new CustomEvent('neko:compact-surface-resize-width-change', {
      detail: { width: compactSurfaceEffectiveWidth },
    }));
  }, [applyCompactSurfaceResizeWidthVar, compactSurfaceEffectiveWidth, isCompactSurface]);

  useEffect(() => () => {
    applyCompactSurfaceResizeWidthVar(null);
  }, [applyCompactSurfaceResizeWidthVar]);

  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const clampExistingWidth = () => {
      if (isDesktopCompactSurfaceLayoutActive()) {
        setCompactSurfaceResizeWidth(null);
        applyCompactSurfaceResizeWidthVar(null);
        return;
      }
      setCompactSurfaceResizeWidth(current => (
        current === null ? current : getClampedCompactSurfaceResizeWidth(current)
      ));
    };
    window.addEventListener('resize', clampExistingWidth);
    window.addEventListener('neko:desktop-compact-layout-change', clampExistingWidth);
    return () => {
      window.removeEventListener('resize', clampExistingWidth);
      window.removeEventListener('neko:desktop-compact-layout-change', clampExistingWidth);
    };
  }, [getClampedCompactSurfaceResizeWidth, isCompactSurface]);

  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const syncAppliedResizeWidth = (event: Event) => {
      if (isDesktopCompactSurfaceLayoutActive()) {
        setCompactSurfaceResizeWidth(null);
        applyCompactSurfaceResizeWidthVar(null);
        return;
      }
      const resizeState = compactSurfaceResizeStateRef.current;
      if (!resizeState) return;
      const width = Number((event as CustomEvent).detail?.width);
      if (!Number.isFinite(width) || width <= 0) return;
      const appliedWidth = getClampedCompactSurfaceResizeWidth(width);
      resizeState.lastWidth = appliedWidth;
      applyCompactSurfaceResizeWidthVar(appliedWidth);
      setCompactSurfaceResizeWidth(appliedWidth);
    };
    window.addEventListener('neko:compact-surface-layout-change', syncAppliedResizeWidth);
    return () => {
      window.removeEventListener('neko:compact-surface-layout-change', syncAppliedResizeWidth);
    };
  }, [applyCompactSurfaceResizeWidthVar, getClampedCompactSurfaceResizeWidth, isCompactSurface]);

  const dispatchCompactToolFanOpenState = useCallback((open: boolean) => {
    window.dispatchEvent(new CustomEvent('neko:compact-tool-fan-open-state-change', {
      detail: { open, layout: 'row', timestamp: Date.now() },
    }));
  }, []);

  const resetCompactInputToolFanHoverBlock = useCallback(() => {
    compactInputToolFanHoverInsideRef.current = false;
    compactInputToolFanSuppressHoverUntilLeaveRef.current = false;
  }, []);

  const closeCompactInputToolFan = useCallback(() => {
    compactInputToolFanOpenIntentRef.current = null;
    compactInputToolFanOpenRef.current = false;
    setCompactInputToolFanOpen(false);
    setToolMenuOpen(false);
    dispatchCompactToolFanOpenState(false);
  }, [dispatchCompactToolFanOpenState]);

  const closeCompactToolRowAfterHoverExit = useCallback(() => {
    resetCompactInputToolFanHoverBlock();
    if (compactInputToolFanOpenIntentRef.current === 'hover'
      && !compactInputToolFanRef.current?.contains(document.activeElement)) {
      closeCompactInputToolFan();
    }
  }, [closeCompactInputToolFan, resetCompactInputToolFanHoverBlock]);

  useEffect(() => {
    if (!isCompactSurface) return;
    const frameId = window.requestAnimationFrame(() => {
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-change'));
    });
    return () => window.cancelAnimationFrame(frameId);
  }, [activeAvatarToolId, compactInputToolFanOpen, effectiveCompactChatState, isCompactSurface, toolMenuOpen]);

  const openCompactInputToolFan = useCallback((intent: 'click' | 'hover', options?: { ignoreDisabled?: boolean }) => {
    if (catLocalTextOnly || (!options?.ignoreDisabled && composerDisabled) || compactInputHasPayload) return false;
    if (compactInputToolFanOpenIntentRef.current !== 'click') {
      compactInputToolFanOpenIntentRef.current = intent;
    }
    if (!compactInputToolFanOpenRef.current) {
      compactInputToolFanOpenRef.current = true;
      setCompactInputToolFanOpen(true);
      dispatchCompactToolFanOpenState(true);
    }
    return true;
  }, [
    catLocalTextOnly,
    compactInputHasPayload,
    composerDisabled,
    dispatchCompactToolFanOpenState,
  ]);

  const shouldOpenCompactToolFanOnHover = useCallback((pointerType: string) => {
    return pointerType === 'mouse' || pointerType === '';
  }, []);

  const isCompactInputToolPointerInToggleHoverRegion = useCallback((clientX: number, clientY: number, relatedTarget?: EventTarget | null) => {
    if (relatedTarget instanceof Node && compactInputToolToggleRef.current?.contains(relatedTarget)) return true;
    if (!Number.isFinite(clientX) || !Number.isFinite(clientY)) return false;
    const toggleRect = compactInputToolToggleRef.current?.getBoundingClientRect();
    if (!toggleRect || toggleRect.width <= 0 || toggleRect.height <= 0) return false;
    const centerX = toggleRect.left + (toggleRect.width / 2);
    const centerY = toggleRect.top + (toggleRect.height / 2);
    const radius = (Math.max(toggleRect.width, toggleRect.height) / 2) + COMPACT_INPUT_TOOL_TOGGLE_HOVER_OUTSET;
    return Math.hypot(clientX - centerX, clientY - centerY) <= radius;
  }, []);

  const isCompactInputToolPointerInHoverRegion = useCallback((clientX: number, clientY: number, target?: EventTarget | null) => {
    if (isCompactInputToolPointerInToggleHoverRegion(clientX, clientY, target)) return true;
    if (!compactInputToolFanOpenRef.current || !Number.isFinite(clientX) || !Number.isFinite(clientY)) return false;
    const frame = compactInputShellRef.current?.querySelector('.compact-chat-surface-frame')?.getBoundingClientRect();
    if (!frame) return false;
    if (isPointInCompactInputPill(clientX, clientY, frame)) return true;

    const row = compactToolRowScrollRef.current?.querySelector('.compact-input-tool-row-list')?.getBoundingClientRect();
    return !!row && isPointInCompactToolRowHoverRegion(clientX, clientY, frame, row);
  }, [isCompactInputToolPointerInToggleHoverRegion]);

  const handleCompactInputToolHoverEnter = useCallback((event: ReactPointerEvent) => {
    if (!shouldOpenCompactToolFanOnHover(event.pointerType)) return;
    if (compactInputToolFanSuppressHoverUntilLeaveRef.current) return;
    if (compactInputToolFanHoverInsideRef.current && compactInputToolFanOpenRef.current) return;
    compactInputToolFanHoverInsideRef.current = true;
    openCompactInputToolFan('hover');
  }, [openCompactInputToolFan, shouldOpenCompactToolFanOnHover]);

  const handleCompactInputToolHoverLeave = useCallback((event: ReactPointerEvent) => {
    if (!shouldOpenCompactToolFanOnHover(event.pointerType) || compactToolOriginDragRef.current) return;
    if (isCompactInputToolPointerInHoverRegion(event.clientX, event.clientY, event.relatedTarget)) return;
    closeCompactToolRowAfterHoverExit();
  }, [closeCompactToolRowAfterHoverExit, isCompactInputToolPointerInHoverRegion, shouldOpenCompactToolFanOnHover]);

  const closeCompactInputToolFanFromUserClick = useCallback(() => {
    compactInputToolFanSuppressHoverUntilLeaveRef.current = true;
    closeCompactInputToolFan();
    window.requestAnimationFrame(() => {
      compactInputToolToggleRef.current?.focus({ preventScroll: true });
    });
  }, [closeCompactInputToolFan]);

  const clearActiveAvatarToolAndCloseCompactFan = useCallback(() => {
    clearActiveAvatarToolSelection({ insideHostWindow: true });
    closeCompactInputToolFanFromUserClick();
  }, [clearActiveAvatarToolSelection, closeCompactInputToolFanFromUserClick]);

  const toggleCompactInputToolFanByClick = useCallback(() => {
    if (compactInputToolFanOpenRef.current && compactInputToolFanOpenIntentRef.current === 'click') {
      closeCompactInputToolFanFromUserClick();
      return;
    }
    compactInputToolFanSuppressHoverUntilLeaveRef.current = false;
    openCompactInputToolFan('click');
  }, [closeCompactInputToolFanFromUserClick, openCompactInputToolFan]);

  // Pressing and dragging the toggle, the yarn ball, or the input frame moves the surface.
  // Keep a separate suppression flag for the click synthesized after that gesture.
  const clearCompactToolOriginDocumentListeners = useCallback(() => {
    const cleanup = compactToolOriginDocumentCleanupRef.current;
    compactToolOriginDocumentCleanupRef.current = null;
    cleanup?.();
  }, []);

  const dispatchCompactToolOriginDragMove = useCallback((event: Pick<PointerEvent, 'pointerId' | 'clientX' | 'clientY' | 'screenX' | 'screenY'>) => {
    const state = compactToolOriginDragRef.current;
    if (!state || state.pointerId !== event.pointerId || !state.moved || state.hostDragEnded) return false;
    if (state.lastForwardedClientX === event.clientX && state.lastForwardedClientY === event.clientY) {
      return false;
    }
    state.lastForwardedClientX = event.clientX;
    state.lastForwardedClientY = event.clientY;
    state.lastForwardedScreenX = event.screenX;
    state.lastForwardedScreenY = event.screenY;
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-move', {
      detail: {
        pointerId: state.pointerId,
        clientX: event.clientX,
        clientY: event.clientY,
        screenX: event.screenX,
        screenY: event.screenY,
      },
    }));
    return true;
  }, []);

  const dispatchCompactToolOriginDragEnd = useCallback((
    event: Pick<PointerEvent, 'pointerId' | 'clientX' | 'clientY' | 'screenX' | 'screenY'>,
    reason?: string,
  ) => {
    const state = compactToolOriginDragRef.current;
    if (!state || state.pointerId !== event.pointerId || !state.moved || state.hostDragEnded) return false;
    state.hostDragEnded = true;
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-end', {
      detail: {
        pointerId: state.pointerId,
        clientX: event.clientX,
        clientY: event.clientY,
        screenX: event.screenX,
        screenY: event.screenY,
        reason: reason || 'pointerend',
      },
    }));
    return true;
  }, []);

  const updateCompactToolOriginDragFromPointer = useCallback((event: Pick<PointerEvent, 'pointerId' | 'clientX' | 'clientY' | 'screenX' | 'screenY'>) => {
    const state = compactToolOriginDragRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    if (state.moved) {
      dispatchCompactToolOriginDragMove(event);
      return;
    }
    const dx = event.clientX - state.startClientX;
    const dy = event.clientY - state.startClientY;
    if (Math.hypot(dx, dy) < COMPACT_INPUT_TOOL_ORIGIN_DRAG_THRESHOLD) return;
    state.moved = true;
    state.lastForwardedClientX = event.clientX;
    state.lastForwardedClientY = event.clientY;
    state.lastForwardedScreenX = event.screenX;
    state.lastForwardedScreenY = event.screenY;
    // 吞掉本次指针序列随后补发的 click，避免拖完误触发 toggle 展开 / 工具按钮。
    // 一直 armed 到那次 click 被消费（或下次原点/轮盘按下清零）——不能用定时器，慢速拖拽
    // 往往远超任何固定时长，定时器会在 release click 之前清掉、导致拖完轮盘被误开关。
    compactToolOriginSuppressClickRef.current = true;
    // 拖动是「移动对话框」手势而非工具/输入手势，收起轮盘。
    closeCompactInputToolFan();
    // 把 surface 拖拽交给宿主，锚点用按下点（而非当前点），同时带上当前点。
    // Wayland 下宿主优先用 renderer client delta，避免 screenX/screenY 在合成器下不可靠。
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-grab', {
      detail: {
        pointerId: state.pointerId,
        clientX: state.startClientX,
        clientY: state.startClientY,
        screenX: state.startScreenX,
        screenY: state.startScreenY,
        currentClientX: event.clientX,
        currentClientY: event.clientY,
        currentScreenX: event.screenX,
        currentScreenY: event.screenY,
      },
    }));
  }, [closeCompactInputToolFan, dispatchCompactToolOriginDragMove]);

  const dispatchCompactToolOriginDragPrime = useCallback((event: ReactPointerEvent) => {
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-prime', {
      detail: {
        pointerId: event.pointerId,
        clientX: event.clientX,
        clientY: event.clientY,
        screenX: event.screenX,
        screenY: event.screenY,
      },
    }));
  }, []);

  const dispatchCompactToolOriginDragPrimeEnd = useCallback((pointerId: number) => {
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-prime-end', {
      detail: { pointerId },
    }));
  }, []);

  const finishCompactToolOriginDragFromPointer = useCallback((
    event: Pick<PointerEvent, 'pointerId' | 'clientX' | 'clientY' | 'screenX' | 'screenY'> & { type?: string },
  ) => {
    const state = compactToolOriginDragRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    dispatchCompactToolOriginDragEnd(event, event.type);
    if (!state.primeEnded) {
      state.primeEnded = true;
      dispatchCompactToolOriginDragPrimeEnd(state.pointerId);
    }
    const captureTarget = state.captureTarget;
    compactToolOriginDragRef.current = null;
    clearCompactToolOriginDocumentListeners();
    if (captureTarget && typeof captureTarget.releasePointerCapture === 'function') {
      try {
        if (captureTarget.hasPointerCapture?.(event.pointerId)) {
          captureTarget.releasePointerCapture(event.pointerId);
        }
      } catch (_) {}
    }
    // 无移动 = 点按：toggle 交给自身 onClick；fan 原点已由 onPointerDownCapture 收起。这里不再处理。
  }, [
    clearCompactToolOriginDocumentListeners,
    dispatchCompactToolOriginDragEnd,
    dispatchCompactToolOriginDragPrimeEnd,
  ]);

  const cancelCompactToolOriginDrag = useCallback((reason: string) => {
    const state = compactToolOriginDragRef.current;
    if (!state) {
      clearCompactToolOriginDocumentListeners();
      return;
    }
    const pointerId = state.pointerId;
    dispatchCompactToolOriginDragEnd({
      pointerId,
      clientX: state.lastForwardedClientX ?? state.startClientX,
      clientY: state.lastForwardedClientY ?? state.startClientY,
      screenX: state.lastForwardedScreenX ?? state.startScreenX,
      screenY: state.lastForwardedScreenY ?? state.startScreenY,
    }, reason);
    if (!state.primeEnded) {
      state.primeEnded = true;
      dispatchCompactToolOriginDragPrimeEnd(pointerId);
    }
    const captureTarget = state.captureTarget;
    compactToolOriginDragRef.current = null;
    clearCompactToolOriginDocumentListeners();
    if (captureTarget && typeof captureTarget.releasePointerCapture === 'function') {
      try {
        if (captureTarget.hasPointerCapture?.(pointerId)) {
          captureTarget.releasePointerCapture(pointerId);
        }
      } catch (_) {}
    }
  }, [
    clearCompactToolOriginDocumentListeners,
    dispatchCompactToolOriginDragEnd,
    dispatchCompactToolOriginDragPrimeEnd,
  ]);

  const beginCompactToolOriginDrag = useCallback((event: ReactPointerEvent) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    const eventTarget = event.target instanceof Element ? event.target : null;
    if (eventTarget?.closest('textarea, input, [contenteditable]:not([contenteditable="false"])')) return;
    const existing = compactToolOriginDragRef.current;
    // 毛线球和外壳都会收到同一次按下。任务栏上松手时 pointerup 到不了窗口，
    // 鼠标 pointerId 仍是上一次的，必须把新的按下当成新拖动，否则第一下会被吞掉。
    if (existing && existing.pointerId === event.pointerId && existing.nativeEvent === event.nativeEvent) return;
    if (existing) {
      cancelCompactToolOriginDrag(existing.pointerId === event.pointerId ? 'lost-pointerup' : 'replaced');
    } else {
      clearCompactToolOriginDocumentListeners();
    }
    // 每次新的原点按下都清掉可能残留的抑制标志（上一次拖拽若没补发 click 会留下 true），
    // 保证本次点按/拖拽自洁——抑制只靠「拖动置位 + click 消费 / 下次按下清零」，不再用定时器。
    compactToolOriginSuppressClickRef.current = false;
    const captureTarget = event.target instanceof Element
      ? event.target
      : (event.currentTarget instanceof Element ? event.currentTarget : null);
    try {
      captureTarget?.setPointerCapture?.(event.pointerId);
    } catch (_) {}
    dispatchCompactToolOriginDragPrime(event);
    compactToolOriginDragRef.current = {
      pointerId: event.pointerId,
      startClientX: event.clientX,
      startClientY: event.clientY,
      startScreenX: event.screenX,
      startScreenY: event.screenY,
      moved: false,
      captureTarget,
      nativeEvent: event.nativeEvent,
    };
    const pointerId = event.pointerId;
    const handleDocumentPointerMove = (nativeEvent: PointerEvent) => {
      if (nativeEvent.pointerId !== pointerId) return;
      updateCompactToolOriginDragFromPointer(nativeEvent);
    };
    const handleDocumentPointerEnd = (nativeEvent: PointerEvent) => {
      if (nativeEvent.pointerId !== pointerId) return;
      finishCompactToolOriginDragFromPointer(nativeEvent);
    };
    document.addEventListener('pointermove', handleDocumentPointerMove, true);
    document.addEventListener('pointerup', handleDocumentPointerEnd, true);
    document.addEventListener('pointercancel', handleDocumentPointerEnd, true);
    compactToolOriginDocumentCleanupRef.current = () => {
      document.removeEventListener('pointermove', handleDocumentPointerMove, true);
      document.removeEventListener('pointerup', handleDocumentPointerEnd, true);
      document.removeEventListener('pointercancel', handleDocumentPointerEnd, true);
    };
  }, [
    cancelCompactToolOriginDrag,
    clearCompactToolOriginDocumentListeners,
    dispatchCompactToolOriginDragPrime,
    finishCompactToolOriginDragFromPointer,
    updateCompactToolOriginDragFromPointer,
  ]);

  const updateCompactToolOriginDrag = useCallback((event: ReactPointerEvent) => {
    updateCompactToolOriginDragFromPointer(event.nativeEvent);
  }, [updateCompactToolOriginDragFromPointer]);

  const endCompactToolOriginDrag = useCallback((event: ReactPointerEvent) => {
    finishCompactToolOriginDragFromPointer(event.nativeEvent);
  }, [finishCompactToolOriginDragFromPointer]);

  const suppressCompactToolOriginClickAfterDrag = useCallback((event: ReactMouseEvent) => {
    if (!compactToolOriginSuppressClickRef.current) return;
    compactToolOriginSuppressClickRef.current = false;
    event.preventDefault();
    event.stopPropagation();
  }, []);

  useEffect(() => () => {
    cancelCompactToolOriginDrag('unmount');
  }, [cancelCompactToolOriginDrag]);

  const audioMessageActiveRef = useRef(audioMessageActive);
  useLayoutEffect(() => {
    audioMessageActiveRef.current = audioMessageActive;
  }, [audioMessageActive]);

  const collapseCompactInputIfEmpty = useCallback((options?: { ignoreFocusedShell?: boolean }) => {
    // A blur can queue this callback before the microphone click starts recording.
    if (audioMessageActiveRef.current) return;
    if (!isCompactSurface) return;
    if (effectiveCompactChatState !== 'input') return;
    if (compactInputToolFanOpenRef.current) return;
    if (draftRef.current.trim().length > 0) return;
    if (!theaterActive && composerAttachments.length > 0) return;
    // Native guide controls live in another window, so focus cannot identify them.
    if (!options?.ignoreFocusedShell && document.querySelector('.click-guide-layer.click-guide-native')) return;
    const activeElement = document.activeElement;
    if (
      !options?.ignoreFocusedShell
      && activeElement instanceof Node
      && (
        !!compactInputShellRef.current?.contains(activeElement)
        || (
          activeElement instanceof Element
          && !!activeElement.closest('.compact-export-history-anchor, .compact-history-visibility-handle, .click-guide-layer, .click-guide-choice')
        )
      )
    ) {
      return;
    }
    requestCompactChatState('default');
  }, [
    composerAttachments.length,
    effectiveCompactChatState,
    isCompactSurface,
    requestCompactChatState,
    theaterActive,
  ]);

  useEffect(() => {
    if (!isCompactSurface || composerHidden) {
      resetCompactInputToolFanHoverBlock();
      return;
    }

    const handlePointerMove = (event: PointerEvent) => {
      if (compactToolOriginDragRef.current || !shouldOpenCompactToolFanOnHover(event.pointerType)) return;
      const pointerInHoverRegion = isCompactInputToolPointerInHoverRegion(event.clientX, event.clientY, event.target);
      if (compactInputToolFanSuppressHoverUntilLeaveRef.current) {
        if (!pointerInHoverRegion) {
          resetCompactInputToolFanHoverBlock();
        }
        return;
      }
      if (pointerInHoverRegion) compactInputToolFanHoverInsideRef.current = true;
      if (
        !compactInputHasPayload
        && !composerDisabled
        && isCompactInputToolPointerInToggleHoverRegion(event.clientX, event.clientY, event.target)
      ) {
        if (!compactInputToolFanOpenRef.current) {
          openCompactInputToolFan('hover');
        }
        return;
      }
      if (compactInputToolFanOpenRef.current && !pointerInHoverRegion) {
        closeCompactToolRowAfterHoverExit();
      }
    };
    const handlePointerOut = (event: PointerEvent) => {
      if (!event.relatedTarget && !compactToolOriginDragRef.current
        && shouldOpenCompactToolFanOnHover(event.pointerType)
        && !isCompactInputToolPointerInHoverRegion(event.clientX, event.clientY)) {
        closeCompactToolRowAfterHoverExit();
      }
    };
    const handleDesktopHoverPointer = (event: Event) => {
      if (compactInputToolFanOpenIntentRef.current !== 'hover'
        || compactInputToolFanRef.current?.dataset.compactInputToolFanOpen !== 'true'
        || compactToolOriginDragRef.current || compactSurfaceResizeStateRef.current) return;
      const point = (event as CustomEvent<{ clientX: number; clientY: number }>).detail;
      if (!point || !Number.isFinite(point.clientX) || !Number.isFinite(point.clientY)) return;
      if (isCompactInputToolPointerInHoverRegion(point.clientX, point.clientY)) {
        compactInputToolFanHoverInsideRef.current = true;
        return;
      }
      const outsideWindow = point.clientX < 0 || point.clientX >= window.innerWidth
        || point.clientY < 0 || point.clientY >= window.innerHeight;
      if (outsideWindow && document.querySelector('.click-guide-layer.click-guide-native')) return;
      closeCompactToolRowAfterHoverExit();
      if (outsideWindow) {
        collapseCompactInputIfEmpty({ ignoreFocusedShell: true });
      }
    };

    window.addEventListener('pointermove', handlePointerMove, true);
    window.addEventListener('pointerout', handlePointerOut, true);
    window.addEventListener('neko:desktop-compact-hover-pointer', handleDesktopHoverPointer);
    return () => {
      window.removeEventListener('pointermove', handlePointerMove, true);
      window.removeEventListener('pointerout', handlePointerOut, true);
      window.removeEventListener('neko:desktop-compact-hover-pointer', handleDesktopHoverPointer);
    };
  }, [
    collapseCompactInputIfEmpty,
    compactInputHasPayload,
    composerHidden,
    composerDisabled,
    isCompactInputToolPointerInHoverRegion,
    isCompactInputToolPointerInToggleHoverRegion,
    isCompactSurface,
    openCompactInputToolFan,
    resetCompactInputToolFanHoverBlock,
    closeCompactToolRowAfterHoverExit,
    shouldOpenCompactToolFanOnHover,
  ]);

  const scheduleCompactInputCollapse = useCallback(() => {
    window.setTimeout(() => {
      collapseCompactInputIfEmpty();
    }, 0);
  }, [collapseCompactInputIfEmpty]);

  const scheduleForcedCompactInputCollapse = useCallback(() => {
    window.setTimeout(() => {
      collapseCompactInputIfEmpty({ ignoreFocusedShell: true });
    }, 0);
  }, [collapseCompactInputIfEmpty]);

  useEffect(() => {
    if (!isCompactSurface) return;
    if (effectiveCompactChatState !== 'input') return;

    const isInsideCompactInputIsland = (target: EventTarget | null) => (
      target instanceof Node
      && (
        !!compactInputShellRef.current?.contains(target)
        || !!compactInputToolFanRef.current?.contains(target)
        || !!compactChoiceLayerRef.current?.contains(target)
        || !!compactVisitLayerRef.current?.contains(target)
        || (
          target instanceof Element
          && !!target.closest('.compact-export-history-anchor, .compact-history-visibility-handle, .click-guide-layer, .click-guide-choice')
        )
      )
    );

    const handlePointerDown = (event: PointerEvent) => {
      if (isInsideCompactInputIsland(event.target)) return;
      scheduleForcedCompactInputCollapse();
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      scheduleForcedCompactInputCollapse();
    };

    document.addEventListener('pointerdown', handlePointerDown, true);
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true);
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [effectiveCompactChatState, isCompactSurface, scheduleForcedCompactInputCollapse]);

  const compactInputActive = effectiveCompactChatState === 'input';
  const watchCompactWindowBlur = compactInputActive || compactInputToolFanOpen;
  useEffect(() => {
    if (!isCompactSurface || !watchCompactWindowBlur) return;
    const isDesktopWindow = document.body.matches('.electron-chat-window.subtitle-web-host');
    if (!compactInputActive && !isDesktopWindow) return;

    const desktopInputShell = isDesktopWindow && compactInputActive ? compactInputShellRef.current : null;
    // Chromium can keep the textarea focused when the Electron window loses focus.
    const syncDesktopWindowFocus = (focused = document.hasFocus()) => {
      desktopInputShell?.toggleAttribute('data-compact-window-focused', focused);
    };
    const handleWindowFocus = () => syncDesktopWindowFocus(true);
    let blurTimer: number | undefined;
    const handleWindowBlur = () => {
      syncDesktopWindowFocus();
      if (document.querySelector('.click-guide-layer.click-guide-native')) return;
      window.clearTimeout(blurTimer);
      // Next tick, not a grace period. Leaving the app reports hasFocus false.
      // Moving into a history-card iframe blurs this window while the document
      // still has focus, so leave the input and tools open in that case.
      blurTimer = window.setTimeout(() => {
        blurTimer = undefined;
        const focused = document.hasFocus();
        syncDesktopWindowFocus(focused);
        if (focused || document.querySelector('.click-guide-layer.click-guide-native')) return;
        if (isDesktopWindow && compactInputToolFanOpenRef.current) {
          resetCompactInputToolFanHoverBlock();
          closeCompactInputToolFan();
        }
        collapseCompactInputIfEmpty({ ignoreFocusedShell: true });
      }, 0);
    };

    if (desktopInputShell) {
      syncDesktopWindowFocus();
      window.addEventListener('focus', handleWindowFocus);
    }
    window.addEventListener('blur', handleWindowBlur);
    return () => {
      window.clearTimeout(blurTimer);
      if (desktopInputShell) {
        window.removeEventListener('focus', handleWindowFocus);
        desktopInputShell.removeAttribute('data-compact-window-focused');
      }
      window.removeEventListener('blur', handleWindowBlur);
    };
  }, [
    closeCompactInputToolFan,
    collapseCompactInputIfEmpty,
    compactInputActive,
    isCompactSurface,
    resetCompactInputToolFanHoverBlock,
    watchCompactWindowBlur,
  ]);

  useEffect(() => {
    if (!compactInputToolFanOpen) return;
    const shouldCloseForDisabled = composerDisabled && !toolMenuOpen;
    if (!isCompactSurface || composerHidden || shouldCloseForDisabled || compactInputHasPayload) {
      closeCompactInputToolFan();
    }
  }, [
    closeCompactInputToolFan,
    compactInputHasPayload,
    compactInputToolFanOpen,
    composerDisabled,
    composerHidden,
    isCompactSurface,
    toolMenuOpen,
  ]);

  useEffect(() => {
    if (!catLocalTextOnly) return;
    closeCompactInputToolFan();
    setToolMenuOpen(false);
    setAvatarToolManagerOpen(false);
    setCompactExportControlsOpen(false);
    setCompactExportPreviewOpen(false);
    clearActiveAvatarToolSelection();
  }, [catLocalTextOnly, clearActiveAvatarToolSelection, closeCompactInputToolFan]);

  useEffect(() => {
    if (!catLocalTextOnly) setCatDraft('');
  }, [catLocalTextOnly]);

  useEffect(() => {
    if (!isCompactSurface) return;

    const handleDesktopCompactPointerOutside = () => {
      if (document.querySelector('.click-guide-layer.click-guide-native')) return;
      // The host hit rectangles have gaps. An open row uses the pointer's
      // coordinates to decide hover exit and keeps a clicked row pinned.
      if (compactInputToolFanOpenRef.current) return;
      resetCompactInputToolFanHoverBlock();
      collapseCompactInputIfEmpty({ ignoreFocusedShell: true });
    };

    window.addEventListener('neko:desktop-compact-pointer-outside', handleDesktopCompactPointerOutside);
    return () => {
      window.removeEventListener('neko:desktop-compact-pointer-outside', handleDesktopCompactPointerOutside);
    };
  }, [
    collapseCompactInputIfEmpty,
    isCompactSurface,
    resetCompactInputToolFanHoverBlock,
  ]);

  useEffect(() => {
    if (!compactInputToolFanOpen) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && (
        compactInputToolToggleRef.current?.contains(target)
        || compactInputToolFanRef.current?.contains(target)
        || compactChoiceLayerRef.current?.contains(target)
      )) {
        return;
      }
      if (target instanceof Node && compactInputToolFanOpenIntentRef.current === 'click' && compactInputShellRef.current?.contains(target)) {
        setToolMenuOpen(false);
        return;
      }
      closeCompactInputToolFan();
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        closeCompactInputToolFan();
      }
    };

    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [closeCompactInputToolFan, compactInputToolFanOpen]);

  useEffect(() => {
    if (!isCompactSurface) {
      setCompactPreviewTextVisible(compactPreviewText);
      previousCompactPreviewTextRef.current = compactPreviewText;
      return;
    }

    if (compactMessagePreview?.isGuide) {
      setCompactPreviewTextVisible(compactPreviewText);
      previousCompactPreviewTextRef.current = compactPreviewText;
      return;
    }

    if (!compactPreviewText) {
      setCompactPreviewTextVisible('');
      previousCompactPreviewTextRef.current = '';
      return;
    }

    let active = true;
    let timeoutId: number | null = null;
    const previousPreviewText = previousCompactPreviewTextRef.current;
    const previousVisibleText = compactPreviewTextVisibleRef.current;
    const seedText = compactPreviewText.startsWith(previousVisibleText)
      ? previousVisibleText
      : compactPreviewText.startsWith(previousPreviewText)
        ? previousPreviewText
        : '';
    setCompactPreviewTextVisible(seedText);
    previousCompactPreviewTextRef.current = compactPreviewText;

    const run = (index: number) => {
      if (!active) return;
      const nextIndex = Math.min(compactPreviewText.length, index + Math.max(1, Math.ceil(compactPreviewText.length / 28)));
      setCompactPreviewTextVisible(compactPreviewText.slice(0, nextIndex));
      if (nextIndex >= compactPreviewText.length) {
        return;
      }
      timeoutId = window.setTimeout(() => run(nextIndex), 24);
    };

    if (seedText.length < compactPreviewText.length) {
      timeoutId = window.setTimeout(() => run(seedText.length), 18);
    }

    return () => {
      active = false;
      if (timeoutId !== null) {
        window.clearTimeout(timeoutId);
      }
    };
  }, [compactMessagePreview?.isGuide, compactPreviewText, isCompactSurface]);

  useEffect(() => {
    if (!isCompactSurface) return;
    if (theaterActive) return;
    if (composerAttachments.length === 0) return;
    if (effectiveCompactChatState === 'input') return;
    requestCompactChatState('input');
  }, [composerAttachments.length, effectiveCompactChatState, isCompactSurface, requestCompactChatState, theaterActive]);

  useEffect(() => {
    if (!toolMenuOpen) return;

    const closeMenuOnOutsideClick = (event: MouseEvent) => {
      const menuNode = toolMenuRef.current;
      if (!menuNode) return;
      if (menuNode.contains(event.target as Node)) return;
      if (compactInputToolFanRef.current?.contains(event.target as Node)) return;
      const target = event.target as Element | null;
      if (target?.closest('.avatar-tool-manager-overlay, .avatar-tool-manager-dialog')) return;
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
    const request = avatarToolMenuOpenRequest;
    if (!request || !request.id || request.id === lastAvatarToolMenuOpenRequestIdRef.current) return;
    const requestId = request.id;
    lastAvatarToolMenuOpenRequestIdRef.current = requestId;
    if (request.open) {
      const opened = openCompactInputToolFan('click', { ignoreDisabled: true });
      if (!opened) return;
      if (activeAvatarToolIds.length === 0) {
        restoreDefaultsInMemory();
      }
      clearActiveAvatarToolSelection();
      setToolMenuOpen(opened);
      return;
    }
    setToolMenuOpen(false);
  }, [activeAvatarToolIds.length, avatarToolMenuOpenRequest, clearActiveAvatarToolSelection, openCompactInputToolFan, restoreDefaultsInMemory]);

  useEffect(() => {
    const request = compactToolFanOpenRequest;
    if (!request || !request.id || request.id === lastCompactToolFanOpenRequestIdRef.current) return;
    lastCompactToolFanOpenRequestIdRef.current = request.id;
    if (request.open) {
      lastCompactToolFanOpenRequestIdRef.current = request.id;
      const requestReason = typeof request.reason === 'string' ? request.reason : '';
      const requestIntent = requestReason.startsWith('desktop-compact-tool-toggle')
        && !requestReason.startsWith('desktop-compact-tool-toggle-click') ? 'hover' : 'click';
      const opened = openCompactInputToolFan(requestIntent, { ignoreDisabled: true });
      if (!opened) return;
      return;
    }
    closeCompactInputToolFan();
  }, [closeCompactInputToolFan, compactToolFanOpenRequest, openCompactInputToolFan]);

  function restoreCompactExportHistoryToBottomForOutgoingMessage() {
    if (compactExportHistoryOpen) {
      setCompactExportAutoScrollToBottom(true);
    }
  }

  function focusCompactInputForContinuousTyping() {
    const inputNode = compactInputRef.current;
    if (!inputNode || inputNode.disabled || inputNode.readOnly) return;
    const activeElement = document.activeElement;
    if (
      activeElement instanceof Node
      && compactInputShellRef.current
      && !compactInputShellRef.current.contains(activeElement)
    ) return;
    inputNode.focus();
    const selectionEnd = inputNode.value.length;
    inputNode.setSelectionRange(selectionEnd, selectionEnd);
  }

  function submitDraft(
    draftOverride?: string,
    submitMethod: ComposerSubmitPayload['submitMethod'] = 'button',
    { refocusCompactInput = true }: { refocusCompactInput?: boolean } = {},
  ) {
    if (compactTextEntryLocked) return;
    if (submittingRef.current) return;
    const text = (draftOverride ?? visibleDraft).trim();
    if (!text && (theaterActive || catLocalTextOnly || composerAttachments.length === 0)) return;
    // 小剧场激活时不能回退到普通聊天；宿主回调尚未就绪时保留草稿等待重试。
    if (theaterActive && !onTheaterSubmit) return;
    closeCompactInputToolFan();
    submittingRef.current = true;
    let shouldRefocusCompactInput = false;
    try {
      if (theaterActive) {
        onTheaterSubmit?.(text);
      } else {
        onComposerSubmit?.({ text, submitMethod });
      }
      if (theaterActive) {
        setTheaterDraft('');
      } else if (catLocalTextOnly) {
        setCatDraft('');
      } else {
        setDraft('');
      }
      restoreCompactExportHistoryToBottomForOutgoingMessage();
      shouldRefocusCompactInput = refocusCompactInput
        && isCompactSurface
        && effectiveCompactChatState === 'input'
        && text.length > 0;
    } finally {
      requestAnimationFrame(() => {
        submittingRef.current = false;
        if (shouldRefocusCompactInput) {
          focusCompactInputForContinuousTyping();
        }
      });
    }
  }

  function completeComposerEnterCycle() {
    const shouldSubmit = composerEnterCycleActiveRef.current
      && !composerEnterCycleShiftRef.current
      && !composerEnterCycleImeRef.current
      && !composerIsComposingRef.current
      && !composerImeCommitPendingRef.current;
    const draftBeforeEnter = composerEnterCycleDraftRef.current;
    const shouldRestoreDraft = composerEnterCycleLineBreakRef.current
      && !composerEnterCycleShiftRef.current;

    composerEnterCycleActiveRef.current = false;
    composerEnterCycleShiftRef.current = false;
    composerEnterCycleImeRef.current = false;
    composerEnterCycleLineBreakRef.current = false;
    composerEnterCycleDraftRef.current = '';
    composerImeCommitPendingRef.current = false;

    return { draftBeforeEnter, shouldRestoreDraft, shouldSubmit };
  }

  const compactToolActionsDisabled = composerDisabled || !compactInputToolFanOpen;
  const pinCompactToolRowOpen = () => {
    compactInputToolFanOpenIntentRef.current = 'click';
  };
  const runCompactToolAction = (action: (() => void) | undefined) => () => {
    if (compactToolActionsDisabled) return;
    pinCompactToolRowOpen();
    action?.();
  };

  const syncCompactAvatarToolAnchor = useCallback(() => {
    const row = compactInputToolFanRef.current;
    const button = compactAvatarToolButtonRef.current;
    const menu = row?.querySelector<HTMLElement>('.avatar-tool-quickbar');
    if (!row || !button || !menu) return;
    const rowRect = row.getBoundingClientRect();
    const buttonRect = button.getBoundingClientRect();
    const menuWidth = menu.offsetWidth;
    if (buttonRect.right <= rowRect.left || buttonRect.left >= rowRect.right) {
      if (rowRect.width > 0) setToolMenuOpen(false);
      return;
    }
    const viewport = window.visualViewport;
    const viewportLeft = viewport?.offsetLeft ?? 0;
    const viewportRight = viewportLeft + (viewport?.width ?? window.innerWidth);
    const center = buttonRect.left + buttonRect.width / 2;
    const inset = 8 + menuWidth / 2;
    const anchor = clamp(center, viewportLeft + inset, viewportRight - inset);
    row.style.setProperty('--compact-avatar-tool-anchor-x', (anchor - rowRect.left) + 'px');
  }, []);

  useLayoutEffect(() => {
    if (!toolMenuOpen || !compactInputToolFanOpen) return;
    const row = compactInputToolFanRef.current;
    const menu = row?.querySelector<HTMLElement>('.avatar-tool-quickbar');
    if (!row || !menu) return;
    syncCompactAvatarToolAnchor();
    const observer = typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(syncCompactAvatarToolAnchor)
      : null;
    observer?.observe(row);
    observer?.observe(menu);
    window.addEventListener('resize', syncCompactAvatarToolAnchor);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', syncCompactAvatarToolAnchor);
    };
  }, [compactInputToolFanOpen, syncCompactAvatarToolAnchor, toolMenuOpen]);

  useEffect(() => {
    if (!compactInputToolFanOpen) return;
    const scroller = compactToolRowScrollRef.current;
    if (!scroller) return;
    const scrollOnWheel = (event: WheelEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.shiftKey || event.deltaX || !event.deltaY) return;
      const maxScroll = scroller.scrollWidth - scroller.clientWidth;
      if (maxScroll <= 0) return;
      const unit = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16
        : event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? scroller.clientWidth
          : 1;
      const next = clamp(scroller.scrollLeft + event.deltaY * unit, 0, maxScroll);
      if (next === scroller.scrollLeft) return;
      event.preventDefault();
      scroller.scrollLeft = next;
    };
    scroller.addEventListener('wheel', scrollOnWheel, { passive: false });
    return () => scroller.removeEventListener('wheel', scrollOnWheel);
  }, [compactInputToolFanOpen]);

  const compactToolRowScrollFrameRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (compactToolRowScrollFrameRef.current !== null) {
      window.cancelAnimationFrame(compactToolRowScrollFrameRef.current);
    }
  }, []);

  const syncCompactToolRowAfterScroll = () => {
    if (compactToolRowScrollFrameRef.current !== null) return;
    compactToolRowScrollFrameRef.current = window.requestAnimationFrame(() => {
      compactToolRowScrollFrameRef.current = null;
      syncCompactAvatarToolAnchor();
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-change'));
    });
  };
  const compactToolToggleActsAsSubmit = effectiveCompactChatState === 'input' && compactInputHasPayload;
  const compactToolToggleVisible = isCompactSurface
    && !composerHidden
    && (!theaterActive || compactToolToggleActsAsSubmit)
    && (!catLocalTextOnly || compactToolToggleActsAsSubmit);
  const compactInputToolToggleButton = compactToolToggleVisible ? (
    <button
      className={`send-button-circle compact-input-tool-toggle${compactInputToolFanOpen ? ' is-open' : ''}`}
      ref={compactInputToolToggleRef}
      type={compactToolToggleActsAsSubmit ? 'submit' : 'button'}
      data-compact-no-drag="true"
      data-compact-hit-region="true"
      data-compact-hit-region-id="input:tool-toggle"
      data-compact-hit-region-kind="input-tool-toggle"
      aria-label={compactToolToggleActsAsSubmit ? sendButtonLabel : overflowMenuAriaLabel}
      aria-controls={compactToolToggleActsAsSubmit ? undefined : 'compact-input-tool-row'}
      aria-expanded={compactToolToggleActsAsSubmit ? undefined : compactInputToolFanOpen}
      disabled={compactToolToggleActsAsSubmit ? !canSubmit : composerDisabled}
      onPointerEnter={compactToolToggleActsAsSubmit ? undefined : handleCompactInputToolHoverEnter}
      onPointerLeave={compactToolToggleActsAsSubmit ? undefined : handleCompactInputToolHoverLeave}
      onPointerDown={compactToolToggleActsAsSubmit ? undefined : beginCompactToolOriginDrag}
      onPointerMove={compactToolToggleActsAsSubmit ? undefined : updateCompactToolOriginDrag}
      onPointerUp={compactToolToggleActsAsSubmit ? undefined : endCompactToolOriginDrag}
      onPointerCancel={compactToolToggleActsAsSubmit ? undefined : endCompactToolOriginDrag}
      onBlur={scheduleCompactInputCollapse}
      onClick={compactToolToggleActsAsSubmit ? (event) => {
        // A real pointer click is explicit user intent to send, even if an IME
        // composition is still active. Implicit keyboard submits have detail=0.
        composerExplicitPointerSubmitRef.current = event.detail > 0;
      } : () => {
        // 拖动文本框后补发的 click 已在 origin-drag 里置位抑制，这里消费掉，避免误展开/收起轮盘。
        if (compactToolOriginSuppressClickRef.current) {
          compactToolOriginSuppressClickRef.current = false;
          return;
        }
        toggleCompactInputToolFanByClick();
      }}
    >
      <img
        className={compactToolToggleActsAsSubmit ? undefined : 'compact-input-tool-toggle-icon'}
        src={compactToolToggleActsAsSubmit ? '/static/icons/send_new_icon.png' : '/static/icons/dropdown_arrow.png'}
        alt=""
        aria-hidden="true"
      />
    </button>
  ) : null;

  // compact 输入框/胶囊左侧毛绒球：点按=折叠为 minimized（毛绒球小窗口），按住拖>6px=拖动整个 surface。
  // 复用与右侧工具轮盘原点对偶的 origin-drag 手势：data-compact-no-drag 让宿主被动 hit-test 不重复起拖，
  // 真正拖拽经 neko:compact-surface-drag-grab 交宿主接管（web: startDrag / Electron: preload 原生窗口拖拽）。
  const compactMinimizeLabel = i18n('chat.reactWindowMinimize', 'Minimize');
  const compactMinimizeButton = (
    <button
      type="button"
      className="compact-chat-minimize-ball"
      aria-label={compactMinimizeLabel}
      data-neko-tooltip={compactMinimizeLabel}
      data-neko-tooltip-variant="compact-tool"
      data-neko-tooltip-placement="top"
      data-compact-no-drag="true"
      data-compact-hit-region="true"
      data-compact-hit-region-id="input:minimize"
      data-compact-hit-region-kind="input-minimize"
      onPointerDown={beginCompactToolOriginDrag}
      onPointerMove={updateCompactToolOriginDrag}
      onPointerUp={endCompactToolOriginDrag}
      onPointerCancel={endCompactToolOriginDrag}
      onClick={() => {
        // 拖动后补发的 click 已在 origin-drag 里置位抑制，这里消费掉；仅「无拖动的纯点按」折叠。
        if (compactToolOriginSuppressClickRef.current) {
          compactToolOriginSuppressClickRef.current = false;
          return;
        }
        // onCompactMinimizeRequest 是可选 prop：真正把 surfaceMode 切到 'minimized'
        // 的是宿主回调，切回 minimized 后才会复位 compactCollapsing。宿主没传回调时
        // 若仍 setCompactCollapsing(true)，模式永不变、collapsing 永不复位，蓝条/胶囊
        // 会一直卡在折叠样式（CodeRabbit Major）。所以缺回调时直接早退、不进折叠态。
        if (!onCompactMinimizeRequest) {
          return;
        }
        clearActiveAvatarToolSelection();
        // #3 折叠时若历史区已开，异步触发其收回动画（与折叠并行，不阻塞）。
        // 用 persist:false：只播收回动画、不把「关闭」写进偏好；并记下恢复后重开，
        // 这样 minimize→恢复后历史区按折叠前状态重新打开（不把临时折叠误当偏好变更）。
        if (compactExportHistoryOpen) {
          compactHistoryReopenAfterRestoreRef.current = true;
          closeCompactExportHistory({ persist: false });
        }
        // #2 折叠时蓝条（历史区开关）淡出。compactCollapsing→true 给蓝条加 is-collapsing。
        setCompactCollapsing(true);
        onCompactMinimizeRequest();
      }}
    >
      <span
        className="compact-chat-minimize-ball-icon"
        aria-hidden="true"
      />
    </button>
  );

  const compactAvatarButtonLabel = activeToolItem
    ? clearAvatarToolAriaLabel
    : i18n('chat.avatarToolsButtonAriaLabel', 'Avatar tools');

  const compactToolButtonRegion = (id: string, label: string) => ({
    'data-compact-tool-id': id,
    'data-compact-hit-region': 'true',
    'data-compact-hit-region-id': 'tool:' + id,
    'data-compact-hit-region-kind': 'tool-button',
    'data-neko-tooltip': label,
    'data-neko-tooltip-variant': 'compact-tool',
    'data-neko-tooltip-placement': 'top',
  });

  function updateCompactToolRowMouseHover(event: ReactPointerEvent<HTMLDivElement>) {
    event.currentTarget.toggleAttribute('data-compact-mouse-hover', shouldOpenCompactToolFanOnHover(event.pointerType));
  }

  const compactInputToolFanNode = compactToolToggleVisible && !catLocalTextOnly ? (
    <div
      ref={compactInputToolFanRef}
      id="compact-input-tool-row"
      className="compact-input-tool-fan"
      role="group"
      aria-label={overflowMenuAriaLabel}
      aria-hidden={!compactInputToolFanOpen}
      data-compact-geometry-item="toolFan"
      data-compact-geometry-owner="surface"
      data-compact-no-drag="true"
      data-compact-tool-layout="row"
      data-compact-input-tool-fan-open={compactInputToolFanOpen ? 'true' : 'false'}
      data-compact-input-tool-fan-interactive={compactInputToolFanOpen ? 'true' : 'false'}
      onPointerEnter={handleCompactInputToolHoverEnter}
      onPointerLeave={handleCompactInputToolHoverLeave}
      onBlur={(event) => {
        if (event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget)) return;
        if (compactInputToolFanOpenIntentRef.current === 'hover' && !compactInputToolFanHoverInsideRef.current) {
          closeCompactInputToolFan();
        }
      }}
    >
      <div
        ref={compactToolRowScrollRef}
        className="compact-input-tool-row-scroll"
        onPointerOver={updateCompactToolRowMouseHover}
        onPointerDownCapture={updateCompactToolRowMouseHover}
        onScroll={syncCompactToolRowAfterScroll}
        onFocus={(event) => {
          const target = event.target;
          if (!(target instanceof HTMLButtonElement) || !target.dataset.compactToolId) return;
          const scroller = event.currentTarget;
          const viewport = scroller.getBoundingClientRect();
          const button = target.getBoundingClientRect();
          if (button.left < viewport.left) {
            scroller.scrollLeft += button.left - viewport.left;
          } else if (button.right > viewport.right) {
            scroller.scrollLeft += button.right - viewport.right;
          }
        }}
      >
        <div className="compact-input-tool-row-list">
          <button
            className="composer-tool-btn compact-input-tool-item compact-input-tool-item-import"
            type="button"
            aria-label={resolvedImportImageAriaLabel}
            disabled={compactToolActionsDisabled}
            {...compactToolButtonRegion('import', importImageButtonLabel)}
            onClick={runCompactToolAction(onComposerImportImage)}
          >
            <img src="/static/icons/import_image_icon.png" alt="" aria-hidden="true" />
          </button>
          <button
            className="composer-tool-btn compact-input-tool-item compact-input-tool-item-screenshot"
            type="button"
            aria-label={resolvedScreenshotAriaLabel}
            disabled={compactToolActionsDisabled}
            {...compactToolButtonRegion('screenshot', screenshotButtonLabel)}
            onClick={runCompactToolAction(onComposerScreenshot)}
          >
            <img src="/static/icons/screenshot_new_icon.png" alt="" aria-hidden="true" />
          </button>
          <button
            className={'composer-tool-btn composer-translate-btn compact-input-tool-item compact-input-tool-item-translate' + (translateEnabled ? ' is-active' : '')}
            type="button"
            aria-label={resolvedTranslateAriaLabel}
            aria-pressed={translateEnabled}
            disabled={compactToolActionsDisabled}
            data-compact-tool-active={translateEnabled ? 'true' : 'false'}
            {...compactToolButtonRegion('translate', translateButtonLabel)}
            onClick={runCompactToolAction(onTranslateToggle)}
          >
            <img src="/static/icons/translate_icon.png" alt="" aria-hidden="true" />
          </button>
          <div
            className="composer-tool-menu compact-input-tool-item compact-input-tool-item-avatar"
            ref={toolMenuRef}
            data-compact-tool-active={toolMenuOpen || activeToolItem ? 'true' : 'false'}
          >
            <button
              ref={compactAvatarToolButtonRef}
              className={'composer-tool-btn composer-emoji-btn' + (toolMenuOpen || activeToolItem ? ' is-active' : '')}
              type="button"
              aria-label={compactAvatarButtonLabel}
              aria-controls={toolMenuOpen ? 'composer-avatar-tool-quickbar' : undefined}
              aria-expanded={toolMenuOpen}
              disabled={compactToolActionsDisabled}
              {...compactToolButtonRegion('avatar', compactAvatarButtonLabel)}
              onClick={runCompactToolAction(() => {
                if (activeToolItem) {
                  clearActiveAvatarToolAndCloseCompactFan();
                  return;
                }
                setToolMenuOpen(open => !open);
              })}
            >
              <img src="/static/icons/emoji_icon.png" alt="" aria-hidden="true" />
            </button>
          </div>
          <button
            className="composer-tool-btn compact-input-tool-item compact-input-tool-item-jukebox"
            type="button"
            aria-label={jukeboxButtonAriaLabel}
            disabled={compactToolActionsDisabled}
            {...compactToolButtonRegion('jukebox', jukeboxButtonLabel)}
            onClick={runCompactToolAction(onJukeboxClick)}
          >
            <img src="/static/icons/jukebox_icon.png" alt="" aria-hidden="true" />
          </button>
          <button
            className={'composer-tool-btn compact-input-tool-item compact-input-tool-item-export' + (compactExportControlsVisible ? ' is-active' : '')}
            type="button"
            aria-label={compactExportControlsButtonLabel}
            aria-pressed={compactExportControlsVisible}
            disabled={compactToolActionsDisabled}
            data-compact-tool-active={compactExportControlsVisible ? 'true' : 'false'}
            {...compactToolButtonRegion('export', compactExportControlsButtonLabel)}
            onClick={runCompactToolAction(handleCompactExportControlsToggle)}
          >
            <svg viewBox="0 0 1024 1024" width="24" height="24" fill="currentColor" aria-hidden="true">
              <path d="M855.467 501.333c-17.067 0-32 14.934-32 32v198.4c0 70.4-59.734 130.134-130.134 130.134H356.267c-83.2 0-151.467-66.134-151.467-149.334V358.4c0-64 53.333-117.333 117.333-117.333h168.534c17.066 0 32-14.934 32-32s-14.934-32-32-32H322.133c-100.266 0-181.333 81.066-181.333 181.333v352c0 117.333 96 213.333 215.467 213.333h337.066c106.667 0 194.134-87.466 194.134-194.133V533.333c0-17.066-14.934-32-32-32zM680.533 256H761.6L458.667 569.6A30.933 30.933 0 0 0 480 622.933c8.533 0 17.067-4.266 23.467-10.666l305.066-313.6v89.6c0 17.066 14.934 32 32 32s32-14.934 32-32v-147.2c0-27.734-23.466-51.2-51.2-51.2h-140.8c-17.066 0-32 14.933-32 32s14.934 34.133 32 34.133z" />
            </svg>
          </button>
          <button
            className={'composer-tool-btn composer-galgame-btn compact-input-tool-item compact-input-tool-item-galgame' + (galgameModeEnabled ? ' is-active' : '')}
            type="button"
            aria-label={resolvedGalgameAriaLabel}
            aria-pressed={galgameModeEnabled}
            disabled={compactToolActionsDisabled}
            data-compact-tool-active={galgameModeEnabled ? 'true' : 'false'}
            {...compactToolButtonRegion('galgame', galgameToggleButtonLabel)}
            onClick={runCompactToolAction(onGalgameModeToggle)}
          >
            <span className="composer-galgame-btn-glyph" aria-hidden="true">G</span>
          </button>
        </div>
      </div>
      {toolMenuOpen && compactInputToolFanOpen ? (
        <AvatarToolQuickbar
          activeToolIds={activeAvatarToolIds}
          activeAvatarToolId={activeAvatarToolId}
          availableTools={toolIconItems}
          disabled={compactToolActionsDisabled}
          getToolVariant={(toolId) => (
            activeAvatarToolId === toolId ? effectiveAvatarToolVariant : 'primary'
          )}
          onToolClick={(item, event) => {
            if (compactToolActionsDisabled) return;
            handleAvatarQuickbarToolClick(item, event);
            closeCompactInputToolFanFromUserClick();
          }}
          onEditClick={(event) => {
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
        />
      ) : null}
    </div>
  ) : null;
  const composerAttachmentPreviewNode = !theaterActive && !catLocalTextOnly && composerAttachments.length > 0 ? (
    <div
      className={`composer-attachment-viewport${isCompactSurface ? ' composer-attachment-viewport-compact' : ''}`}
      aria-label={composerAttachmentsAriaLabel}
      data-compact-geometry-item={isCompactSurface ? 'attachments' : undefined}
      data-compact-geometry-owner={isCompactSurface ? 'surface' : undefined}
      data-compact-no-drag={isCompactSurface ? 'true' : undefined}
    >
      <div className="composer-attachments" role="list">
        {composerAttachments.map((attachment) => (
          <figure key={attachment.id} className="composer-attachment-card" role="listitem">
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
              aria-disabled={composerDisabled}
              disabled={composerDisabled}
              onClick={() => {
                if (!composerDisabled) {
                  onComposerRemoveAttachment?.(attachment.id);
                }
              }}
            />
          </figure>
        ))}
      </div>
    </div>
  ) : null;

  function prepareComposerOptionMarquee(
    event: ReactMouseEvent<HTMLButtonElement> | ReactFocusEvent<HTMLButtonElement>,
  ) {
    const button = event.currentTarget;
    const text = button.querySelector<HTMLElement>('.composer-galgame-option-text');
    const inner = button.querySelector<HTMLElement>('.composer-galgame-option-text-inner');

    button.removeAttribute('data-composer-option-marquee');
    button.style.removeProperty('--composer-option-marquee-distance');
    button.style.removeProperty('--composer-option-marquee-duration');

    if (!text || !inner) return;

    const overflowDistance = Math.ceil(inner.scrollWidth - text.clientWidth);
    if (overflowDistance <= COMPOSER_OPTION_MARQUEE_MIN_DISTANCE) return;

    const distance = overflowDistance + COMPOSER_OPTION_MARQUEE_END_PADDING;

    const duration = Math.min(
      Math.max(
        Math.ceil((distance / COMPOSER_OPTION_MARQUEE_PIXELS_PER_SECOND) * 1000),
        COMPOSER_OPTION_MARQUEE_MIN_DURATION_MS,
      ),
      COMPOSER_OPTION_MARQUEE_MAX_DURATION_MS,
    );

    button.style.setProperty('--composer-option-marquee-distance', `${distance}px`);
    button.style.setProperty('--composer-option-marquee-duration', `${duration}ms`);
    button.setAttribute('data-composer-option-marquee', 'true');
  }

  function clearComposerOptionMarquee(
    event: ReactMouseEvent<HTMLButtonElement> | ReactFocusEvent<HTMLButtonElement>,
  ) {
    event.currentTarget.removeAttribute('data-composer-option-marquee');
    event.currentTarget.style.removeProperty('--composer-option-marquee-distance');
    event.currentTarget.style.removeProperty('--composer-option-marquee-duration');
  }

  const choiceLayerNode = (
    <div
      className={`composer-choice-layer${isCompactSurface ? ' compact-chat-choice-anchor' : ''}`}
      ref={isCompactSurface ? compactChoiceLayerRef : undefined}
      data-compact-geometry-item={isCompactSurface ? 'choice' : undefined}
      data-compact-geometry-owner={isCompactSurface ? 'surface' : undefined}
      data-compact-no-drag={isCompactSurface ? 'true' : undefined}
      data-choice-layer-open={compactChoiceLayerOpen ? 'true' : 'false'}
      data-chat-surface-mode={chatSurfaceMode}
      data-compact-choice-placement={isCompactSurface ? 'below' : undefined}
      data-compact-tool-layout={isCompactSurface ? 'row' : undefined}
    >
      {galgameStyleOptionsVisible ? (
        <div
          className={`composer-galgame-slot${compactChoiceLayerOpen && galgameStyleOptionsVisible ? ' is-open' : ''}`}
          data-neko-capture-mask="choices"
          aria-hidden={!(compactChoiceLayerOpen && galgameStyleOptionsVisible)}
        >
          <div
            className={`composer-galgame-options${visibleGalgameStyleLoading ? ' is-loading' : ''}`}
            role="group"
            aria-label={theaterOptionsVisible ? i18n('theater.actionChoicesTitle', 'Suggested replies') : galgameToggleButtonLabel}
          >
            {visibleGalgameStyleOptions.length > 0
              ? visibleGalgameStyleOptions.slice(0, 3).map((option, index) => (
                  <button
                    key={`${index}-${option.label}`}
                    type="button"
                    className="composer-galgame-option"
                    disabled={composerDisabled || visibleGalgameStyleLoading}
                    tabIndex={compactChoiceLayerOpen && galgameStyleOptionsVisible ? 0 : -1}
                    onMouseEnter={prepareComposerOptionMarquee}
                    onMouseLeave={clearComposerOptionMarquee}
                    onFocus={prepareComposerOptionMarquee}
                    onBlur={clearComposerOptionMarquee}
                    onClick={() => {
                      if (submittingRef.current) return;
                      submittingRef.current = true;
                      try {
                        restoreCompactExportHistoryToBottomForOutgoingMessage();
                        if (theaterOptionsVisible) {
                          // 小剧场推荐输入是“点击即提交”的快捷动作，不写入胶囊输入框草稿。
                          onTheaterSuggestedInputSelect?.(option.text);
                        } else {
                          onGalgameOptionSelect?.(option);
                        }
                        requestCompactChatState('default');
                      } finally {
                        requestAnimationFrame(() => { submittingRef.current = false; });
                      }
                    }}
                  >
                    <span className="composer-galgame-option-label" aria-hidden="true">{option.label}.</span>
                    <span className="composer-galgame-option-text">
                      <span className="composer-galgame-option-text-inner">{option.text}</span>
                    </span>
                  </button>
                ))
              : visibleGalgameStyleLoading
                ? ['A', 'B', 'C'].map((label) => (
                    <button
                      key={label}
                      type="button"
                      className="composer-galgame-option is-placeholder"
                      disabled
                      tabIndex={-1}
                    >
                      <span className="composer-galgame-option-label" aria-hidden="true">{label}.</span>
                      <span className="composer-galgame-option-text">
                        <span className="composer-galgame-option-text-inner">{galgameLoadingLabel}</span>
                      </span>
                    </button>
                  ))
                : null}
          </div>
        </div>
      ) : null}
      {choicePromptHasOptions ? (
        <div
          className={`composer-galgame-slot composer-choice-slot${compactChoiceLayerOpen ? ' is-open' : ''} is-${choicePrompt.source}`}
          data-neko-capture-mask="choices"
          aria-hidden={compactChoiceLayerOpen ? 'false' : 'true'}
          data-choice-source={choicePrompt.source}
        >
          {choicePrompt.source === 'mini_game_invite' ? (
            <MiniGameInvitePrompt key={choicePrompt.sessionId} prompt={choicePrompt} presentation="bubble"
              disabled={composerDisabled || !compactChoiceLayerOpen} onSelect={(option) => {
                if (submittingRef.current) return;
                submittingRef.current = true;
                try {
                  restoreCompactExportHistoryToBottomForOutgoingMessage();
                  recordInviteResolution({ prompt: choicePrompt, option, messages, settled: true });
                  onChoiceSelect?.(option, 'mini_game_invite');
                  requestCompactChatState('default');
                } finally {
                  requestAnimationFrame(() => { submittingRef.current = false; });
                }
              }} />
          ) : <div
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
                disabled={composerDisabled}
                onMouseEnter={prepareComposerOptionMarquee}
                onMouseLeave={clearComposerOptionMarquee}
                onFocus={prepareComposerOptionMarquee}
                onBlur={clearComposerOptionMarquee}
                onClick={() => {
                  if (submittingRef.current) return;
                  submittingRef.current = true;
                  try {
                    restoreCompactExportHistoryToBottomForOutgoingMessage();
                    onChoiceSelect?.(option, choicePrompt.source);
                    requestCompactChatState('default');
                  } finally {
                    requestAnimationFrame(() => { submittingRef.current = false; });
                  }
                }}
              >
                <span className="composer-galgame-option-text composer-choice-option-text">
                  <span className="composer-galgame-option-text-inner">{option.label}</span>
                </span>
              </button>
            ))}
          </div>}
        </div>
      ) : null}
    </div>
  );
  const compactChoiceLayerNode = isCompactSurface && !catLocalTextOnly
    ? (typeof document !== 'undefined' ? createPortal(choiceLayerNode, document.body) : choiceLayerNode)
    : null;
  const visitLayerNode = visitBarVisible && visitBar ? (
    <div
      className="composer-visit-layer compact-chat-visit-anchor"
      ref={compactVisitLayerRef}
      data-compact-geometry-item="visit"
      data-compact-geometry-owner="surface"
      data-compact-no-drag="true"
      data-visit-layer-open="true"
      data-chat-surface-mode={chatSurfaceMode}
    >
      <div
        className={`composer-visit-bar is-${visitBar.tone ?? 'idle'}`}
        role="toolbar"
        aria-label={i18n('chat.visitBarAriaLabel', 'Visit')}
      >
        {visitBar.badge ? <span className="composer-visit-bar-badge">{visitBar.badge}</span> : null}
        {visitBar.detail ? <span className="composer-visit-bar-detail">{visitBar.detail}</span> : null}
        {visitBar.actions.map((action) => (
          <button
            key={action.id}
            type="button"
            className={`composer-visit-bar-action is-${action.variant ?? 'secondary'}`}
            disabled={action.disabled}
            aria-pressed={typeof action.pressed === 'boolean' ? action.pressed : undefined}
            data-visit-bar-action={action.id}
            onClick={() => onVisitBarAction?.(action.id)}
          >
            {action.label}
          </button>
        ))}
      </div>
    </div>
  ) : null;
  const compactVisitLayerNode = isCompactSurface && !catLocalTextOnly && visitLayerNode
    ? (typeof document !== 'undefined' ? createPortal(visitLayerNode, document.body) : visitLayerNode)
    : null;
  const theaterHistoryMessages = useMemo<ChatMessage[]>(() => (
    (theaterPresentation.history ?? []).map((entry, index) => ({
      id: `theater:${entry.id}`,
      role: entry.type === 'player_action' ? 'user' : entry.type === 'dialogue' ? 'assistant' : 'system',
      author: entry.author || (entry.type === 'player_action'
        ? i18n('theater.player', 'Player')
        : entry.type === 'dialogue'
          ? (assistantName || 'Neko')
          : i18n('theater.narration', 'Narration')),
      time: '',
      status: entry.status,
      createdAt: index,
      blocks: [{
        type: 'text',
        text: formatTheaterBlockText(entry.type, entry.text, entry.displayKind),
      }],
    }))
  ), [assistantName, theaterPresentation.history]);
  const compactExportHistoryMessages = theaterActive
    ? theaterHistoryMessages
    : compactExportHistoryOpen
      ? messages
      : (compactExportHistoryClosingMessages || messages);
  const compactExportHistoryElement = isCompactSurface && compactExportHistoryMounted ? (
    <CompactExportHistoryPanel
      messages={compactExportHistoryMessages}
      mode={theaterActive ? 'theater' : 'chat'}
      theaterTitle={theaterPresentation.storyTitle}
      theaterEnded={theaterPresentation.sessionEnded === true}
      theaterError={theaterPresentation.errorMessage}
      onTheaterEnd={onTheaterEnd}
      selectedIds={compactExportSelectedIds}
      selectedCount={compactExportSelectedCount}
      selectableCount={compactExportSelectableCount}
      autoScrollToBottom={compactExportAutoScrollToBottom}
      previewOpen={compactExportPreviewOpen}
      controlsOpen={compactExportControlsOpen}
      choiceLayerAbove={false}
      visibilityState={compactExportHistoryOpen ? 'open' : 'closing'}
      thinking={theaterActive ? theaterReplyPending : focusThinking}
      thinkingLabel={theaterActive ? i18n('theater.waitingReply', 'Preparing the next reply…') : undefined}
      failedStatusLabel={failedStatusLabel}
      onAutoScrollToBottomChange={setCompactExportAutoScrollToBottom}
      onToggleMessage={handleCompactExportToggleMessage}
      onSelectAll={handleCompactExportSelectAll}
      onClearSelection={handleCompactExportClearSelection}
      onInvertSelection={handleCompactExportInvertSelection}
      onRequestPreview={handleCompactExportPreviewRequest}
      onClosePreview={handleCompactExportPreviewClose}
      onBuildPreview={handleCompactInlineBuildPreview}
      onCopyExport={handleCompactInlineCopyExport}
      onDownloadExport={handleCompactInlineDownloadExport}
      onAction={onMessageAction}
      historyResizeActive={compactHistoryResizeActive}
      historyResizeContentLocked={compactHistoryResizeContentLocked}
      onHistoryResizePointerDown={handleCompactHistoryResizePointerDown}
      onHistoryResizePointerMove={handleCompactHistoryResizePointerMove}
      onHistoryResizePointerUp={handleCompactHistoryResizePointerUp}
      onHistoryResizePointerCancel={handleCompactHistoryResizePointerCancel}
    />
  ) : null;
  const compactExportHistoryNode = compactExportHistoryElement;
  const compactHistoryVisibilityHandleNode = isCompactSurface ? (
    <button
      className={`compact-history-visibility-handle${compactExportHistoryOpen ? ' is-open' : ''}${compactCollapsing ? ' is-collapsing' : ''}`}
      type="button"
      aria-label={compactExportHistoryToggleLabel}
      aria-expanded={compactExportHistoryOpen}
      data-neko-tooltip={compactExportHistoryToggleLabel}
      disabled={composerDisabled || theaterActive}
      data-compact-geometry-owner="surface"
      data-compact-geometry-item="historyHandle"
      data-compact-no-drag="true"
      data-compact-history-open={compactExportHistoryOpen ? 'true' : 'false'}
      onPointerDown={handleCompactHistoryVisibilityPress}
      onPointerCancel={handleCompactHistoryVisibilityPointerCancel}
      onClick={handleCompactHistoryVisibilityClick}
    >
      <span className="compact-history-visibility-handle-triangle" aria-hidden="true" />
    </button>
  ) : null;
  // 音乐条可见性与「聊天历史折叠」解耦：只要有音乐内容就常显（空态由 CSS `:empty { display:none }`
  // 兜底），不再随历史区收起而隐藏——否则历史默认折叠的 A/B closed 分支会连带看不到主动分享音乐条。
  const compactMusicPlayerVisibility = 'open' as const;
  const compactMusicPlayerMountNode = isCompactSurface ? (
    <div
      id="music-player-mount"
      className="compact-music-player-mount"
      data-music-player-mount="compact-surface"
      data-compact-music-player-visibility={compactMusicPlayerVisibility}
      data-compact-geometry-owner="surface"
      data-compact-geometry-item="musicPlayer"
      data-compact-geometry-hit-scope="children"
      data-compact-no-drag="true"
      aria-hidden={compactMusicPlayerVisibility === 'open' ? undefined : true}
    />
  ) : null;
  const compactSurfaceShellStyle = isCompactSurface
    && compactSurfaceEffectiveWidth !== null
    && !isDesktopCompactSurfaceLayoutActive()
    ? ({
      '--compact-surface-resize-width': `${compactSurfaceEffectiveWidth}px`,
    } as CSSProperties)
    : undefined;
  const chatBodyNode = isCompactSurface ? (
    <section
      className="chat-body chat-body-compact-surface"
      data-compact-chat-state={effectiveCompactChatState}
      data-compact-has-visible-choices={compactSurfaceChoicesVisible ? 'true' : 'false'}
    >
      <div
        className={`compact-chat-stage compact-chat-stage-${effectiveCompactChatState}`}
        data-compact-chat-state={effectiveCompactChatState}
      >
        <div
          className="compact-chat-stage-body-slot"
          data-compact-stage-slot="body"
          data-compact-stage-fallback="message-list"
        />
      </div>
    </section>
  ) : null;
  const shouldRenderComposerPanel = isCompactSurface || !composerHidden;

  return (
    <main
      className={`app-shell ${surfaceModeClassName}`}
      ref={appShellRef}
      data-chat-surface-mode={chatSurfaceMode}
      data-compact-chat-state={effectiveCompactChatState}
      data-theater-active={theaterActive ? 'true' : 'false'}
      data-compact-export-history-open={isCompactSurface && compactExportHistoryOpen ? 'true' : 'false'}
      data-compact-export-controls-open={isCompactSurface && compactExportControlsVisible ? 'true' : 'false'}
      data-compact-export-preview-open={isCompactSurface && compactExportPreviewOpen ? 'true' : 'false'}
      data-compact-export-selected-count={isCompactSurface ? compactExportSelectedCount : 0}
      data-compact-export-auto-scroll={isCompactSurface && compactExportAutoScrollToBottom ? 'true' : 'false'}
      data-compact-tool-layer-open={isCompactSurface && compactInputToolFanOpen ? 'true' : 'false'}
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
      {compactExportHistoryNode}
      {chatSurfaceMode === 'compact' && !compactExportHistoryMounted && !theaterActive && !catLocalTextOnly ? (
        <CompactAskOrRecommendationPrompt messages={messages} onAction={onMessageAction} />
      ) : null}
      {compactHistoryVisibilityHandleNode}
      {compactMusicPlayerMountNode}
      {compactChoiceLayerNode}
      {compactVisitLayerNode}
      <AvatarToolItemManager
        open={isCompactSurface && !catLocalTextOnly && avatarToolManagerOpen}
        activeToolIds={activeAvatarToolIds}
        availableTools={localAvatarToolCatalog.items}
        runnableToolIds={localAvatarToolCatalog.registry.validIds}
        anchorRect={avatarToolManagerAnchorRect}
        onSave={handleAvatarToolManagerSave}
        onCancel={() => setAvatarToolManagerOpen(false)}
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
      <AvatarToolVisuals model={avatarToolRuntime.visualModel} />
      <section
        className={`chat-window ${surfaceModeClassName}`}
        aria-label={chatWindowAriaLabel}
        data-chat-surface-mode={chatSurfaceMode}
        data-compact-chat-state={effectiveCompactChatState}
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

        {chatBodyNode}

        {shouldRenderComposerPanel ? (
          <footer
            className={`composer-panel ${surfaceModeClassName}${galgameModeEnabled ? ' is-galgame-mode' : ''}`}
            data-chat-surface-mode={chatSurfaceMode}
            data-compact-chat-state={effectiveCompactChatState}
          >
            {!isCompactSurface ? <div id="music-player-mount" className="composer-music-player-mount" /> : null}
            <form className="composer" onSubmit={(event) => {
              event.preventDefault();
              const isExplicitPointerSubmit = composerExplicitPointerSubmitRef.current;
              composerExplicitPointerSubmitRef.current = false;
              // WebKit can dispatch an implicit form submit while Enter is
              // still confirming an IME candidate. Keyboard submission is
              // decided on keyup after the full composition cycle is known.
              if (!isExplicitPointerSubmit
                && (composerEnterCycleActiveRef.current
                  || composerIsComposingRef.current
                  || composerImeCommitPendingRef.current)) {
                return;
              }
              submitDraft(undefined, 'button');
            }}>
              {isCompactSurface ? (
                <div
                  className={`compact-chat-surface-shell${
                    compactCollapsing
                      ? ' neko-compact-collapsing'
                      : compactExpanding
                        ? ' neko-compact-expanding'
                        : ''
                  }`}
                  ref={compactInputShellRef}
                  data-compact-tool-layout="row"
                  data-compact-chat-state={effectiveCompactChatState}
                  data-compact-tool-layer-open={compactToolToggleVisible && compactInputToolFanOpen ? 'true' : 'false'}
                  style={compactSurfaceShellStyle}
                  onBlurCapture={effectiveCompactChatState === 'input' ? scheduleCompactInputCollapse : undefined}
                >
                  <div
                    className="compact-chat-resize-handle compact-chat-resize-handle-left"
                    data-compact-resize-side="left"
                    data-compact-geometry-item="resizeHandle"
                    data-compact-geometry-owner="surface"
                    data-compact-no-drag="true"
                    aria-hidden="true"
                    onPointerDown={(event) => handleCompactSurfaceResizePointerDown('left', event)}
                    onPointerMove={handleCompactSurfaceResizePointerMove}
                    onPointerUp={handleCompactSurfaceResizePointerUp}
                    onPointerCancel={handleCompactSurfaceResizePointerCancel}
                    onLostPointerCapture={handleCompactSurfaceResizePointerCancel}
                  />
                  <div
                    className="compact-chat-resize-handle compact-chat-resize-handle-right"
                    data-compact-resize-side="right"
                    data-compact-geometry-item="resizeHandle"
                    data-compact-geometry-owner="surface"
                    data-compact-no-drag="true"
                    aria-hidden="true"
                    onPointerDown={(event) => handleCompactSurfaceResizePointerDown('right', event)}
                    onPointerMove={handleCompactSurfaceResizePointerMove}
                    onPointerUp={handleCompactSurfaceResizePointerUp}
                    onPointerCancel={handleCompactSurfaceResizePointerCancel}
                    onLostPointerCapture={handleCompactSurfaceResizePointerCancel}
                  />
                  <div
                    className="compact-chat-surface-frame"
                    data-compact-geometry-item={effectiveCompactChatState === 'input' ? 'input' : 'capsule'}
                    data-compact-geometry-owner="surface"
                    data-compact-drag-surface="true"
                    data-audio-message-active={audioMessageActive ? 'true' : undefined}
                    data-compact-chat-state={effectiveCompactChatState}
                    data-compact-geometry-part={effectiveCompactChatState === 'input' ? 'inputBody' : 'capsuleBody'}
                    data-compact-geometry-hit-scope={!composerHidden ? 'children' : undefined}
                    data-compact-tool-toggle-visible={compactToolToggleVisible ? 'true' : 'false'}
                    onPointerDownCapture={() => {
                      // A new press on a no-drag control can follow a drag that never generated a click.
                      compactToolOriginSuppressClickRef.current = false;
                    }}
                    onPointerDown={beginCompactToolOriginDrag}
                    onPointerMove={updateCompactToolOriginDrag}
                    onPointerUp={endCompactToolOriginDrag}
                    onPointerCancel={endCompactToolOriginDrag}
                    onClickCapture={suppressCompactToolOriginClickAfterDrag}
                  >
                    <div className="compact-chat-refraction" aria-hidden="true">
                      <span className="compact-chat-refraction-rose" />
                      <span className="compact-chat-refraction-violet" />
                      <span className="compact-chat-refraction-blue" />
                    </div>
                    {/* 点按毛绒球折叠，拖动毛绒球移动紧凑窗。 */}
                    {compactMinimizeButton}
                    {effectiveCompactChatState === 'input' ? (
                      <>
                        <textarea
                          className="composer-input"
                          ref={compactInputRef}
                          data-compact-no-drag="true"
                          data-compact-hit-region="true"
                          data-compact-hit-region-id="input:text"
                          data-compact-hit-region-kind="input-text"
                          placeholder={theaterFreeInputHint || inputPlaceholder}
                          aria-label={inputPlaceholder}
                          rows={1}
                          value={visibleDraft}
                          readOnly={compactTextEntryLocked}
                          disabled={composerDisabled}
                          onChange={(event) => {
                            if (compactTextEntryLocked) return;
                            if (theaterActive) {
                              setTheaterDraft(event.target.value);
                            } else if (catLocalTextOnly) {
                              setCatDraft(event.target.value);
                            } else {
                              setDraft(event.target.value);
                            }
                            if (event.target.value.trim().length > 0) {
                              closeCompactInputToolFan();
                            }
                          }}
                          onInput={(event) => {
                            // Some macOS Chinese IMEs commit an ASCII candidate
                            // without composition events or keyCode 229. Use
                            // the input mutation to distinguish that commit
                            // from WebKit inserting a line break for Enter.
                            if (!composerEnterCycleActiveRef.current) return;

                            const inputEvent = event.nativeEvent as InputEvent;
                            const inputType = inputEvent.inputType;
                            const isLineBreak = inputType === 'insertLineBreak'
                              || inputType === 'insertParagraph';

                            if (isLineBreak) {
                              if (!composerEnterCycleShiftRef.current) {
                                composerEnterCycleLineBreakRef.current = true;
                              }
                              return;
                            }

                            if (inputEvent.isComposing
                              || inputType === 'insertCompositionText'
                              || inputType === 'insertText'
                              || inputType === 'insertReplacementText'
                              || composerImeCommitPendingRef.current) {
                              composerEnterCycleImeRef.current = true;
                              return;
                            }

                            const previousValue = composerEnterCycleDraftRef.current;
                            const currentValue = event.currentTarget.value;
                            const insertedOnlyOneLineBreak = hasSingleInsertedLineBreak(
                              previousValue,
                              currentValue,
                            );

                            if (insertedOnlyOneLineBreak && !composerEnterCycleShiftRef.current) {
                              composerEnterCycleLineBreakRef.current = true;
                            } else if (currentValue !== previousValue) {
                              composerEnterCycleImeRef.current = true;
                            }
                          }}
                          onCompositionStart={() => {
                            composerIsComposingRef.current = true;
                            composerImeCommitPendingRef.current = false;
                          }}
                          onCompositionEnd={() => {
                            composerIsComposingRef.current = false;
                            const endedDuringEnterCycle = composerEnterCycleActiveRef.current;
                            composerImeCommitPendingRef.current = endedDuringEnterCycle;
                            if (endedDuringEnterCycle) {
                              composerEnterCycleImeRef.current = true;
                            }
                          }}
                          onBeforeInput={(event) => {
                            const inputEvent = event.nativeEvent as InputEvent;
                            if (!composerEnterCycleActiveRef.current) return;

                            if (inputEvent.isComposing
                              || inputEvent.inputType === 'insertCompositionText'
                              || composerImeCommitPendingRef.current) {
                              composerEnterCycleImeRef.current = true;
                              return;
                            }

                            if ((inputEvent.inputType === 'insertLineBreak'
                              || inputEvent.inputType === 'insertParagraph')
                              && !composerEnterCycleShiftRef.current) {
                              composerEnterCycleLineBreakRef.current = true;
                              event.preventDefault();
                            }
                          }}
                          onKeyDown={(event) => {
                            if (event.key === 'Enter' && !event.repeat) {
                              const nativeEvent = event.nativeEvent;
                              const isImeEnter = nativeEvent.isComposing
                                || nativeEvent.keyCode === 229
                                || composerIsComposingRef.current
                                || composerImeCommitPendingRef.current;

                              composerEnterCycleActiveRef.current = true;
                              composerEnterCycleShiftRef.current = event.shiftKey;
                              composerEnterCycleImeRef.current = isImeEnter;
                              composerEnterCycleLineBreakRef.current = false;
                              composerEnterCycleDraftRef.current = event.currentTarget.value;

                              // Plain Enter is submitted on keyup so the complete IME cycle can be
                              // classified first, but its textarea newline must be canceled now.
                              if (!event.shiftKey && !isImeEnter) {
                                event.preventDefault();
                              }
                            }
                          }}
                          onKeyUp={(event) => {
                            if (event.key !== 'Enter') {
                              if (!composerIsComposingRef.current) {
                                composerImeCommitPendingRef.current = false;
                              }
                              return;
                            }

                            const {
                              draftBeforeEnter,
                              shouldRestoreDraft,
                              shouldSubmit,
                            } = completeComposerEnterCycle();

                            if (shouldRestoreDraft) {
                              if (theaterActive) {
                                setTheaterDraft(draftBeforeEnter);
                              } else if (catLocalTextOnly) {
                                setCatDraft(draftBeforeEnter);
                              } else {
                                setDraft(draftBeforeEnter);
                              }
                            }

                            if (shouldSubmit) {
                              event.preventDefault();
                              submitDraft(
                                shouldRestoreDraft ? draftBeforeEnter : undefined,
                                'enter',
                              );
                            }
                          }}
                          onPointerUp={() => {
                            if (!composerIsComposingRef.current
                              && !composerEnterCycleActiveRef.current) {
                              composerImeCommitPendingRef.current = false;
                            }
                          }}
                          onBlur={() => {
                            const {
                              draftBeforeEnter,
                              shouldRestoreDraft,
                              shouldSubmit,
                            } = completeComposerEnterCycle();
                            composerIsComposingRef.current = false;
                            composerImeCommitPendingRef.current = false;

                            if (shouldRestoreDraft) {
                              if (theaterActive) {
                                setTheaterDraft(draftBeforeEnter);
                              } else if (catLocalTextOnly) {
                                setCatDraft(draftBeforeEnter);
                              } else {
                                setDraft(draftBeforeEnter);
                              }
                            }

                            if (shouldSubmit) {
                              submitDraft(
                                draftBeforeEnter,
                                'enter',
                                { refocusCompactInput: false },
                              );
                            }
                            scheduleCompactInputCollapse();
                          }}
                        />
                      </>
                    ) : (
                      <>
                        <button
                          className="compact-chat-capsule-button"
                          type="button"
                          data-compact-hit-region="true"
                          data-compact-hit-region-id="capsule:text"
                          data-compact-hit-region-kind="capsule-text"
                          disabled={compactTextEntryLocked}
                          onClick={() => {
                            if (composerHidden) return;
                            if (compactTextEntryLocked) return;
                            requestCompactChatState('input');
                          }}
                        >
                          <span
                            ref={compactPreviewTextRef}
                            className="compact-chat-capsule-text"
                            data-reply-tail-caption-turn-id={compactMessagePreview?.turnId}
                            data-compact-preview-streaming={compactPreviewIsStreaming ? 'true' : 'false'}
                            data-compact-preview-scrollable={compactPreviewAllowsScroll ? 'true' : 'false'}
                            onWheel={handleCompactPreviewWheel}
                          >
                            {compactPreviewDisplayContent}
                          </span>
                          {compactMessagePreview?.isAssistant && !compactSuppressAssistantFallback && compactPreviewDisplayText ? (
                            <ScreenObservationExposure messages={messages} turnId={compactMessagePreview.turnId}
                              onAction={onMessageAction} />
                          ) : null}
                        </button>
                      </>
                    )}
                    {!composerHidden && !compactCollapsing && audioMessageControl}
                    {compactInputToolToggleButton}
                  </div>
                  {composerAttachmentPreviewNode}
                  {compactInputToolFanNode}
                </div>
              ) : null}
            </form>
          </footer>
        ) : null}
      </section>
    </main>
  );
}
