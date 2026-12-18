import BrowserPairing, { openBrowserPairing } from './BrowserPairing';
import { ChatScreenVisibilityProvider, useChatScreenVisibility } from './ChatScreenVisibility';
import { MinimizedChatMessageReport } from './MinimizedChatMessageReport';
import { PowerDetailContext } from './PowerDetailContext';
import { extractBlockPreviewParts, hasRichCompanionPreviewBlock } from './messagePreview';
import {
  memo,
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
  type ReactNode,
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
import FullChatSurface from './FullChatSurface';
import AudioMessageComposer, { useAudioMessageComposer } from './AudioMessageComposer';
import NekoTooltipLayer from './NekoTooltipLayer';
import AvatarToolVisuals from './avatar-tools/presentation';
import { useAvatarToolRuntime } from './avatar-tools/runtime';
import { useLocalAvatarToolCatalog } from './avatar-tools/useLocalAvatarToolCatalog';
import CompactToolHangers, { type CompactToolbarEntry, type CompactToolbarHint } from './CompactToolHangers';
import {
  PlayTogetherPopoverContent,
  WatchTogetherPopoverContent,
  type CompactToolPopoverReserve,
  type CompactToolPopoverSpec,
} from './CompactToolPopover';
import {
  CompactStickerPopoverContent,
  type CompactStickerPopoverView,
} from './CompactStickerPopover';
import { CompactPluginMotif } from './CompactPluginMotif';
import {
  CompactPluginPopoverContent,
  type CompactPluginPopoverView,
} from './CompactPluginPopover';
import { useCompactToolbarStickers } from './useCompactToolbarStickers';
import { readCompactMotionMs } from './compactMotion';
import { getCompactToolbarDepth, getCompactToolbarLayout, getCompactToolbarVisibleLimit, NO_TOOLBAR_INSETS } from './compactToolbarGeometry';
import { useCompactToolbarInsets } from './useCompactToolbarInsets';
import {
  COMPACT_TOOLBAR_MAX_ITEMS,
  DAILY_GUIDE_TOOLBAR_IDS,
  isCompactPluginItemId,
  makeCompactPluginItemId,
  parseCompactPluginId,
  readStoredCompactToolbarIds,
  resolveCompactToolbarGuide,
  type CompactPluginToolbarItemId,
  type CompactToolbarItemId,
} from './compactToolbarItems';
import {
  isPluginAttentionStatus,
  isPluginRunningStatus,
  resolveToolbarPluginAction,
} from './compactToolbarPlugins';
import { useCompactToolbarPlugins } from './useCompactToolbarPlugins';
import { useCompactToolbar } from './useCompactToolbar';
import { CompactYarnFold } from './compactYarnFold';
import { NekoIcon, type NekoIconName } from './NekoIcon';
import { createCompactPointerGuard, type CompactPointerGuard } from './compactPointerGuard';
import {
  COMPACT_ATTACHMENT_ROW_HEIGHT,
  COMPACT_SPEECH_MAX_ROWS,
  COMPACT_SURFACE_LINE_HEIGHT,
  chooseCompactChoicePlacement,
  chooseCompactGrowDirection,
  getCompactSurfaceGeometry,
  getNextCompactSpeechPosition,
  type CompactGrowDirection,
  type CompactSpeechPosition,
} from './compactSurfaceLayout';
import { getCompactHistoryVisibleCap, useCompactStackPlacement } from './useCompactStackPlacement';
import { useFocusGlow } from './useFocusGlow';
import { useGuideChatButtonLock } from './useGuideChatButtonLock';
import { claimOrdinaryDraftRestore } from './theaterDraftRestore';
import CompactExportHistoryPanel, {
  COMPACT_EXPORT_SELECTION_LIMIT,
  isCompactExportMessageSelectable,
  type CompactExportActionRequest,
  type CompactExportPreviewResult,
} from './CompactExportHistoryPanel';
import { getChatCompanionEmptyStateFallback, getChatEmptyStateFallback } from './chat-copy';
import { i18n } from './i18n';
import {
  applyChatCaptionUpdate,
  normalizeCompactCaptionText,
  type ChatCaptionSlice,
  type ChatStore,
  type ChatStoreSlices,
  type ChatTurnLifecycleSlice,
} from './chat-store';
import { shallowEqualObject, useChatStoreSelector } from './useChatStore';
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
  type MiniGameLaunchType,
  type WatchTogetherLaunchRequest,
  type StickerBatchSubmitPayload,
  type StickerOptimisticUpdatePayload,
} from './message-schema';
import {
  getAvatarToolItemLabel,
  type AvatarToolId,
  type AvatarToolItem,
  withAvatarToolAssetVersion,
} from './avatarTools';

export type ChatWindowProps = ChatWindowSchemaProps & {
  audioMessageControl?: import('react').ReactNode;
  audioMessageActive?: boolean;
  onMessageAction?: (message: ChatMessage, action: MessageAction) => void;
  onComposerImportImage?: () => void;
  onComposerScreenshot?: () => void;
  onComposerRemoveAttachment?: (attachmentId: ComposerAttachment['id']) => void;
  onComposerSubmit?: (payload: ComposerSubmitPayload) => unknown;
  onTheaterSubmit?: (text: string) => void;
  onAvatarInteraction?: (payload: AvatarInteractionPayload) => void;
  onAvatarToolStateChange?: (payload: AvatarToolStatePayload) => void;
  onJukeboxClick?: () => void;
  onMiniGameLaunch?: (game: MiniGameLaunchType) => void;
  onWatchTogetherLaunch?: (request: WatchTogetherLaunchRequest) => void;
  onStickerOptimisticUpdate?: (payload: StickerOptimisticUpdatePayload) => void;
  onStickerOptimisticDiscard?: (messageId: string) => void;
  onStickerBatchSubmit?: (payload: StickerBatchSubmitPayload) => unknown;
  onExportConversationClick?: () => void;
  onTranslateToggle?: () => void;
  onGalgameModeToggle?: () => void;
  onGalgameOptionSelect?: (option: GalgameOption) => unknown;
  onTheaterSuggestedInputSelect?: (text: string) => void;
  onTheaterEnd?: () => void;
  // ChoicePrompt remains part of ChatWindowSchemaProps. Keep the legacy galgame
  // callback path until the host fully migrates to the shared choice slot.
  onChoiceSelect?: (option: ChoiceOption, source: ChoicePromptSource) => void;
  onVisitBarAction?: (actionId: string) => void;
  onCompactChatStateChange?: (state: CompactChatState) => void;
  onCompactMinimizeRequest?: () => boolean | void;
  onCompactUnfoldPainted?: () => void;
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
// 在毛线球、右边圆钮或玻璃空白处按下后，指针移动超过此像素阈值即视为「拖动聊天条」，
// 而不是「点一下」。与宿主 surface 拖拽的 CLICK_THRESHOLD(5px) 量级一致。
const COMPACT_INPUT_TOOL_ORIGIN_DRAG_THRESHOLD = 6;
// 一次性的工具：点完那一串收回。开关型（翻译、灵感）和道具点了不收
const COMPACT_ONE_SHOT_TOOLS = new Set<string>(['screenshot', 'import', 'export', 'jukebox']);
// 内置的四个道具是线描图标，和工具一个画法；用户自己做的用它自己的图
const COMPACT_PROP_ICONS: Partial<Record<string, NekoIconName>> = {
  lollipop: 'lollipop',
  fist: 'paw',
  hammer: 'hammer',
  rps: 'rps',
};
const COMPACT_MANAGER_NO_SLOTS: AvatarToolId[] = [];
// 玻璃离屏幕（桌面端是工作区）底边至少留这么多，往下长才算放得下
const COMPACT_GROW_EDGE_GAP = 8;
const COMPACT_GEOMETRY_REFRESH_THROTTLE_MS = 90;
// 条比这还窄时，打了字以后加号不挪出来（文字区太挤）
const COMPACT_PLUS_OUT_MIN_WIDTH = 220;
// 同一次点击被页面和桌面壳各报一次时只算一次
const COMPACT_TOOL_DRAWER_TOGGLE_DEDUPE_MS = 250;
// 她说完以后，上沿那行小字再留 3 秒
const COMPACT_SPEECH_TICKER_LINGER_MS = 3000;
// 鼠标停在她那一行上多久展开全文、移开多久收回
const COMPACT_SPEECH_EXPAND_DELAY_MS = 250;
const COMPACT_SPEECH_COLLAPSE_DELAY_MS = 300;
const COMPACT_SPEECH_LONG_PRESS_MS = 450;
// 发出去以后等她回话：三个点最多挂这么久（她一直不回就回到空着的样子）
const COMPACT_AWAITING_REPLY_MAX_MS = 60000;
// 「是不是同一轮」：同一轮在字幕预览和消息预览里 turnStartId 前缀不同（compact-caption: / assistant-turn:），
// 优先比原始的 turnId，没有才退回 turnStartId
function getCompactPreviewTurnKey(preview: { turnId?: string; turnStartId?: string } | null | undefined): string {
  return preview?.turnId || preview?.turnStartId || '';
}

// 紧凑打字框里字多到在里面滚、光标在最末尾（正在往后打，或者刚粘贴完）：滚到最底。
// 浏览器自己跟光标只滚到「光标那一行刚好露出来」，那样正在打的那一行贴着下沿（被下沿的渐隐吃掉一半），
// 各行也不落在整行的位置上。滚到最底时最后一行落在球和圆钮那一行上，最上面露出来的是一整行。
// 光标在中间（回头改前面的字）时不动，跟浏览器走
// data-scroll-bottom 是滚动渐隐用的标记：上一次滚动时不在最底才有。它在的话说明是人把字翻上去看了
function pinCompactInputToEnd(input: HTMLTextAreaElement) {
  const end = input.value.length;
  const bottom = input.scrollHeight - input.clientHeight;
  if (bottom > 1 && input.selectionStart === end && input.selectionEnd === end) input.scrollTop = bottom;
}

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
// 剧场记录多一行标题和「结束」：和 styles.css 里 .is-theater-history 按剩余空间封顶时扣的一致
const COMPACT_THEATER_HISTORY_CHROME_RESERVE = 84;
const COMPACT_CHOICE_PLACEMENT_HYSTERESIS = 24;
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
  isRichCompanion?: boolean;
};

type DesktopCompactChoicePlacementLayout = {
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

const normalizeCompactPreviewText = normalizeCompactCaptionText;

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
  if (typeof message.spokenStreamText === 'string') {
    const spoken = message.spokenStreamText.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim();
    const companionParts = Array.isArray(message.blocks)
      ? extractBlockPreviewParts(message.blocks, { skipText: true })
          .map((part) => part.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim())
          .filter(Boolean)
      : [];
    return normalizeCompactPreviewText([spoken, ...companionParts].filter(Boolean).join(' '));
  }
  if (!Array.isArray(message.blocks)) {
    return '';
  }

  const text = extractBlockPreviewParts(message.blocks, { includeStatusAndLink: true }).join(' ');

  return normalizeCompactPreviewText(text);
}

function isGuideMessageId(id: unknown): boolean {
  return typeof id === 'string' && id.startsWith('yui-guide-');
}

export function getCompactMessagePreview(messages: ChatMessage[]): CompactMessagePreview | null {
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
    const turnMessages: ChatMessage[] = [];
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
      turnMessages.unshift(message);
    }
    for (const message of turnMessages) {
      const text = getMessageBlockPreviewText(message);
      if (!text) continue;
      turnTexts.push(text);
      turnAuthor = message.author || turnAuthor;
    }
    const turnText = normalizeCompactPreviewText(turnTexts.join(' '));
    if (turnText) {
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

  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const latest = messages[index];
    if (!latest || isGuideMessageId(latest.id)) continue;
    if (latest.blocks.length === 1 && latest.blocks[0]?.type === 'topic-hint') continue;
    if ((latest.role === 'assistant' || latest.role === 'system') && hasRichCompanionPreviewBlock(latest)) {
      const summaryText = getMessageBlockPreviewText(latest);
      if (summaryText) {
        const messageId = String(latest.id || 'companion-preview');
        return {
          messageId,
          turnStartId: latest.turnId ? `assistant-turn:${latest.turnId}` : messageId,
          turnId: latest.turnId,
          author: latest.author || '',
          text: summaryText,
          fullText: summaryText,
          isStreaming: false,
          isAssistant: latest.role === 'assistant',
          isGuide: false,
          isRichCompanion: true,
        };
      }
    }
    break;
  }

  return null;
}

type ToolIconItem = AvatarToolItem;

function getToolItemLabel(item: ToolIconItem): string {
  return getAvatarToolItemLabel(item);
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
  const audioMessageControl = send && target
    ? <AudioMessageComposer composer={audioComposer} entryMic={props.chatSurfaceMode === 'full'} />
    : null;
  const surfaceProps = { ...props, composerDisabled: !!props.composerDisabled || audioComposer.active,
    audioMessageControl, audioMessageActive: audioComposer.active,
  };
  const {
    chatSurfaceMode: _fullOmitChatSurfaceMode,
    compactChatState: _fullOmitCompactChatState,
    compactMinimizeCancelSeq: _fullOmitCompactMinimizeCancelSeq,
    compactUnfoldFrom: _fullOmitCompactUnfoldFrom,
    compactInputLocked: _fullOmitCompactInputLocked,
    goodbyeComposerHidden: _fullOmitGoodbyeComposerHidden,
    compactToolFanOpenRequest: _fullOmitCompactToolFanOpenRequest,
    compactToolWheelRotateRequest: _fullOmitCompactToolWheelRotateRequest,
    compactToolWheelIndexRequest: _fullOmitCompactToolWheelIndexRequest,
    compactHistoryOpenRequest: _fullOmitCompactHistoryOpenRequest,
    onCompactChatStateChange: _fullOmitCompactChatStateChange,
    onCompactMinimizeRequest: _fullOmitCompactMinimizeRequest,
    onCompactUnfoldPainted: _fullOmitCompactUnfoldPainted,
    onExportConversationClick: _fullOmitExportConversationClick,
    ...fullSurfaceRestProps
  } = surfaceProps;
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
    <PowerDetailContext.Provider value={props.onOpenPowerDetail}>
      <ChatScreenVisibilityProvider messages={props.messages || defaultMessages}>
        {props.chatSurfaceMode === 'full'
          ? <FullChatSurface {...fullSurfaceRestProps} chatSurfaceMode="full" />
          : <CompactChatApp {...surfaceProps} />}
        {/* Here too, whichever surface is drawn: the ball the chat folds into is the host's. */}
        <NekoPowerAskWaitingReport messages={props.messages || defaultMessages}
          onChange={props.onNekoPowerAskWaitingChange} />
        <MinimizedChatMessageReport messages={props.messages || defaultMessages}
          onChange={props.onMinimizedChatMessageChange} />
        <BrowserPairing />
        <NekoTooltipLayer />
      </ChatScreenVisibilityProvider>
    </PowerDetailContext.Provider>
  );
}

const selectMessages = (s: ChatStoreSlices) => s.messages;
const selectCaptionSlice = (s: ChatStoreSlices) => s.caption;
const selectTurnLifecycleSlice = (s: ChatStoreSlices) => s.turnLifecycle;
const selectSurfaceSlice = (s: ChatStoreSlices) => s.surface;
const selectExtensionsSlice = (s: ChatStoreSlices) => s.extensions;
const selectIsFullSurface = (s: ChatStoreSlices) => s.surface.chatSurfaceMode === 'full';
const selectOnOpenPowerDetail = (s: ChatStoreSlices) => s.handlers.onOpenPowerDetail;

const selectMessageReportHandlers = (s: ChatStoreSlices) => ({
  onNekoPowerAskWaitingChange: s.handlers.onNekoPowerAskWaitingChange,
  onMinimizedChatMessageChange: s.handlers.onMinimizedChatMessageChange,
});

const selectSurfaceDispatchFields = (s: ChatStoreSlices) => ({
  isFull: s.surface.chatSurfaceMode === 'full',
  catLocalTextOnly: !!s.surface.catLocalTextOnly,
  theaterActive: !!s.extensions.theaterPresentation?.active,
  audioMessageTarget: s.composer.audioMessageTarget,
  composerDisabled: !!s.composer.composerDisabled,
  composerHidden: !!s.composer.composerHidden,
  onComposerAudioMessage: s.handlers.onComposerAudioMessage,
  onAudioMessageActiveChange: s.handlers.onAudioMessageActiveChange,
});

const selectFullSurfaceFields = (s: ChatStoreSlices) => ({
  catLocalTextOnly: s.surface.catLocalTextOnly,
});

const selectFullComposerFields = (s: ChatStoreSlices) => ({
  composerHidden: s.composer.composerHidden,
  composerDisabled: s.composer.composerDisabled,
  composerAttachments: s.composer.composerAttachments,
  inputPlaceholder: s.composer.inputPlaceholder,
  rollbackDraft: s.composer.rollbackDraft,
  _rollbackKey: s.composer._rollbackKey,
  _avatarToolDeactivationKey: s.composer._avatarToolDeactivationKey,
});

const selectFullExtensionsFields = (s: ChatStoreSlices) => ({
  translateEnabled: s.extensions.translateEnabled,
  galgameModeEnabled: s.extensions.galgameModeEnabled,
  galgameOptions: s.extensions.galgameOptions,
  galgameOptionsLoading: s.extensions.galgameOptionsLoading,
  choicePrompt: s.extensions.choicePrompt,
  visitBar: s.extensions.visitBar,
  theaterPresentation: s.extensions.theaterPresentation,
});

const selectFullChromeFields = (s: ChatStoreSlices) => ({
  title: s.chrome.title,
  iconSrc: s.chrome.iconSrc,
  userName: s.chrome.userName,
  assistantName: s.chrome.assistantName,
  sendButtonLabel: s.chrome.sendButtonLabel,
  chatWindowAriaLabel: s.chrome.chatWindowAriaLabel,
  messageListAriaLabel: s.chrome.messageListAriaLabel,
  composerToolsAriaLabel: s.chrome.composerToolsAriaLabel,
  composerAttachmentsAriaLabel: s.chrome.composerAttachmentsAriaLabel,
  importImageButtonLabel: s.chrome.importImageButtonLabel,
  screenshotButtonLabel: s.chrome.screenshotButtonLabel,
  importImageButtonAriaLabel: s.chrome.importImageButtonAriaLabel,
  screenshotButtonAriaLabel: s.chrome.screenshotButtonAriaLabel,
  removeAttachmentButtonAriaLabel: s.chrome.removeAttachmentButtonAriaLabel,
  failedStatusLabel: s.chrome.failedStatusLabel,
  jukeboxButtonLabel: s.chrome.jukeboxButtonLabel,
  jukeboxButtonAriaLabel: s.chrome.jukeboxButtonAriaLabel,
  translateButtonLabel: s.chrome.translateButtonLabel,
  translateButtonAriaLabel: s.chrome.translateButtonAriaLabel,
  galgameToggleButtonLabel: s.chrome.galgameToggleButtonLabel,
  galgameToggleButtonAriaLabel: s.chrome.galgameToggleButtonAriaLabel,
  galgameLoadingLabel: s.chrome.galgameLoadingLabel,
});

const selectFullHandlersFields = (s: ChatStoreSlices) => ({
  onMessageAction: s.handlers.onMessageAction,
  onComposerImportImage: s.handlers.onComposerImportImage,
  onComposerScreenshot: s.handlers.onComposerScreenshot,
  onComposerRemoveAttachment: s.handlers.onComposerRemoveAttachment,
  onComposerSubmit: s.handlers.onComposerSubmit,
  onAvatarInteraction: s.handlers.onAvatarInteraction,
  onAvatarToolStateChange: s.handlers.onAvatarToolStateChange,
  onJukeboxClick: s.handlers.onJukeboxClick,
  onTranslateToggle: s.handlers.onTranslateToggle,
  onGalgameModeToggle: s.handlers.onGalgameModeToggle,
  onGalgameOptionSelect: s.handlers.onGalgameOptionSelect,
  onChoiceSelect: s.handlers.onChoiceSelect,
  onVisitBarAction: s.handlers.onVisitBarAction,
});

const selectCompactComposerFields = (s: ChatStoreSlices) => ({
  composerHidden: s.composer.composerHidden,
  goodbyeComposerHidden: s.composer.goodbyeComposerHidden,
  composerDisabled: s.composer.composerDisabled,
  composerAttachments: s.composer.composerAttachments,
  inputPlaceholder: s.composer.inputPlaceholder,
  rollbackDraft: s.composer.rollbackDraft,
  _rollbackKey: s.composer._rollbackKey,
  _avatarToolDeactivationKey: s.composer._avatarToolDeactivationKey,
});

const selectCompactChromeFields = (s: ChatStoreSlices) => ({
  title: s.chrome.title,
  iconSrc: s.chrome.iconSrc,
  userName: s.chrome.userName,
  assistantName: s.chrome.assistantName,
  sendButtonLabel: s.chrome.sendButtonLabel,
  chatWindowAriaLabel: s.chrome.chatWindowAriaLabel,
  composerAttachmentsAriaLabel: s.chrome.composerAttachmentsAriaLabel,
  importImageButtonLabel: s.chrome.importImageButtonLabel,
  screenshotButtonLabel: s.chrome.screenshotButtonLabel,
  importImageButtonAriaLabel: s.chrome.importImageButtonAriaLabel,
  screenshotButtonAriaLabel: s.chrome.screenshotButtonAriaLabel,
  removeAttachmentButtonAriaLabel: s.chrome.removeAttachmentButtonAriaLabel,
  failedStatusLabel: s.chrome.failedStatusLabel,
  jukeboxButtonAriaLabel: s.chrome.jukeboxButtonAriaLabel,
  translateButtonLabel: s.chrome.translateButtonLabel,
  translateButtonAriaLabel: s.chrome.translateButtonAriaLabel,
  galgameToggleButtonLabel: s.chrome.galgameToggleButtonLabel,
  galgameToggleButtonAriaLabel: s.chrome.galgameToggleButtonAriaLabel,
  galgameLoadingLabel: s.chrome.galgameLoadingLabel,
});

const selectCompactHandlersFields = (s: ChatStoreSlices) => ({
  onMessageAction: s.handlers.onMessageAction,
  onComposerImportImage: s.handlers.onComposerImportImage,
  onComposerScreenshot: s.handlers.onComposerScreenshot,
  onComposerRemoveAttachment: s.handlers.onComposerRemoveAttachment,
  onComposerSubmit: s.handlers.onComposerSubmit,
  onTheaterSubmit: s.handlers.onTheaterSubmit,
  onAvatarInteraction: s.handlers.onAvatarInteraction,
  onAvatarToolStateChange: s.handlers.onAvatarToolStateChange,
  onJukeboxClick: s.handlers.onJukeboxClick,
  onMiniGameLaunch: s.handlers.onMiniGameLaunch,
  onWatchTogetherLaunch: s.handlers.onWatchTogetherLaunch,
  onStickerOptimisticUpdate: s.handlers.onStickerOptimisticUpdate,
  onStickerOptimisticDiscard: s.handlers.onStickerOptimisticDiscard,
  onStickerBatchSubmit: s.handlers.onStickerBatchSubmit,
  onOpenPowerDetail: s.handlers.onOpenPowerDetail,
  onTranslateToggle: s.handlers.onTranslateToggle,
  onGalgameModeToggle: s.handlers.onGalgameModeToggle,
  onGalgameOptionSelect: s.handlers.onGalgameOptionSelect,
  onTheaterSuggestedInputSelect: s.handlers.onTheaterSuggestedInputSelect,
  onTheaterEnd: s.handlers.onTheaterEnd,
  onChoiceSelect: s.handlers.onChoiceSelect,
  onVisitBarAction: s.handlers.onVisitBarAction,
  onCompactChatStateChange: s.handlers.onCompactChatStateChange,
  onCompactMinimizeRequest: s.handlers.onCompactMinimizeRequest,
  onCompactUnfoldPainted: s.handlers.onCompactUnfoldPainted,
});

function StoreScreenVisibilityHost({
  store,
  captionManagedByStore,
  children,
}: {
  store: ChatStore;
  captionManagedByStore: boolean;
  children: ReactNode;
}) {
  const messages = useChatStoreSelector(store, selectMessages);
  const caption = useChatStoreSelector(store, selectCaptionSlice);
  const turnLifecycle = useChatStoreSelector(store, selectTurnLifecycleSlice);
  return (
    <ChatScreenVisibilityProvider
      messages={messages as ChatMessage[]}
      storeCaption={caption}
      storeTurnLifecycle={turnLifecycle}
      captionManagedByStore={captionManagedByStore}
    >
      {children}
    </ChatScreenVisibilityProvider>
  );
}

const StoreMessageReportsHost = memo(function StoreMessageReportsHost({ store }: { store: ChatStore }) {
  const messages = useChatStoreSelector(store, selectMessages);
  const isFull = useChatStoreSelector(store, selectIsFullSurface);
  const handlers = useChatStoreSelector(store, selectMessageReportHandlers, shallowEqualObject);
  const messageList = messages as ChatMessage[];
  useReplyTailPresentation(messageList, false, undefined, false, '', '', true, isFull);
  useNekoPowerAskDrafts(messageList);
  return (
    <>
      <NekoPowerAskWaitingReport messages={messageList} onChange={handlers.onNekoPowerAskWaitingChange} />
      <MinimizedChatMessageReport messages={messageList} onChange={handlers.onMinimizedChatMessageChange} />
    </>
  );
});

type StoreSurfaceBridgeProps = {
  store: ChatStore;
  audioMessageControl: ReactNode;
  audioMessageActive: boolean;
};

// Isolated bridge for FullChatSurface (red line #1: never merges FullChatSurface
// and CompactChatApp into one tree, and subscribes only to slices FullChatSurface reads).
const StoreFullChatSurfaceBridge = memo(function StoreFullChatSurfaceBridge({
  store,
  audioMessageControl,
  audioMessageActive,
}: StoreSurfaceBridgeProps) {
  const messages = useChatStoreSelector(store, selectMessages);
  const surface = useChatStoreSelector(store, selectFullSurfaceFields, shallowEqualObject);
  const composer = useChatStoreSelector(store, selectFullComposerFields, shallowEqualObject);
  const extensions = useChatStoreSelector(store, selectFullExtensionsFields, shallowEqualObject);
  const chrome = useChatStoreSelector(store, selectFullChromeFields, shallowEqualObject);
  const handlers = useChatStoreSelector(store, selectFullHandlersFields, shallowEqualObject);

  return (
    <FullChatSurface
      audioMessageControl={audioMessageControl}
      audioMessageActive={audioMessageActive}
      messages={messages as ChatMessage[]}
      chatSurfaceMode="full"
      catLocalTextOnly={surface.catLocalTextOnly}
      composerHidden={composer.composerHidden}
      composerDisabled={!!composer.composerDisabled || audioMessageActive}
      composerAttachments={composer.composerAttachments as ComposerAttachment[] | undefined}
      inputPlaceholder={composer.inputPlaceholder}
      rollbackDraft={composer.rollbackDraft}
      _rollbackKey={composer._rollbackKey}
      _avatarToolDeactivationKey={composer._avatarToolDeactivationKey}
      translateEnabled={extensions.translateEnabled}
      galgameModeEnabled={extensions.galgameModeEnabled}
      galgameOptions={extensions.galgameOptions as GalgameOption[] | undefined}
      galgameOptionsLoading={extensions.galgameOptionsLoading}
      choicePrompt={extensions.choicePrompt}
      visitBar={extensions.visitBar}
      theaterPresentation={extensions.theaterPresentation}
      title={chrome.title}
      iconSrc={chrome.iconSrc}
      userName={chrome.userName}
      assistantName={chrome.assistantName}
      sendButtonLabel={chrome.sendButtonLabel}
      chatWindowAriaLabel={chrome.chatWindowAriaLabel}
      messageListAriaLabel={chrome.messageListAriaLabel}
      composerToolsAriaLabel={chrome.composerToolsAriaLabel}
      composerAttachmentsAriaLabel={chrome.composerAttachmentsAriaLabel}
      importImageButtonLabel={chrome.importImageButtonLabel}
      screenshotButtonLabel={chrome.screenshotButtonLabel}
      importImageButtonAriaLabel={chrome.importImageButtonAriaLabel}
      screenshotButtonAriaLabel={chrome.screenshotButtonAriaLabel}
      removeAttachmentButtonAriaLabel={chrome.removeAttachmentButtonAriaLabel}
      failedStatusLabel={chrome.failedStatusLabel}
      jukeboxButtonLabel={chrome.jukeboxButtonLabel}
      jukeboxButtonAriaLabel={chrome.jukeboxButtonAriaLabel}
      translateButtonLabel={chrome.translateButtonLabel}
      translateButtonAriaLabel={chrome.translateButtonAriaLabel}
      galgameToggleButtonLabel={chrome.galgameToggleButtonLabel}
      galgameToggleButtonAriaLabel={chrome.galgameToggleButtonAriaLabel}
      galgameLoadingLabel={chrome.galgameLoadingLabel}
      onMessageAction={handlers.onMessageAction}
      onComposerImportImage={handlers.onComposerImportImage}
      onComposerScreenshot={handlers.onComposerScreenshot}
      onComposerRemoveAttachment={handlers.onComposerRemoveAttachment}
      onComposerSubmit={handlers.onComposerSubmit}
      onAvatarInteraction={handlers.onAvatarInteraction}
      onAvatarToolStateChange={handlers.onAvatarToolStateChange}
      onJukeboxClick={handlers.onJukeboxClick}
      onTranslateToggle={handlers.onTranslateToggle}
      onGalgameModeToggle={handlers.onGalgameModeToggle}
      onGalgameOptionSelect={handlers.onGalgameOptionSelect}
      onChoiceSelect={handlers.onChoiceSelect}
      onVisitBarAction={handlers.onVisitBarAction}
    />
  );
});

type StoreCompactBridgeProps = StoreSurfaceBridgeProps & {
  captionManagedByStore: boolean;
};

// Isolated bridge for CompactChatApp (red line #1: stays a separate subtree from
// FullChatSurface and subscribes only to slices CompactChatApp reads).
const StoreCompactChatAppBridge = memo(function StoreCompactChatAppBridge({
  store,
  audioMessageControl,
  audioMessageActive,
  captionManagedByStore,
}: StoreCompactBridgeProps) {
  const messages = useChatStoreSelector(store, selectMessages);
  const caption = useChatStoreSelector(store, selectCaptionSlice);
  const turnLifecycle = useChatStoreSelector(store, selectTurnLifecycleSlice);
  const surface = useChatStoreSelector(store, selectSurfaceSlice);
  const composer = useChatStoreSelector(store, selectCompactComposerFields, shallowEqualObject);
  const extensions = useChatStoreSelector(store, selectExtensionsSlice);
  const chrome = useChatStoreSelector(store, selectCompactChromeFields, shallowEqualObject);
  const handlers = useChatStoreSelector(store, selectCompactHandlersFields, shallowEqualObject);

  return (
    <CompactChatApp
      audioMessageControl={audioMessageControl}
      audioMessageActive={audioMessageActive}
      messages={messages as ChatMessage[]}
      storeCaption={caption}
      storeTurnLifecycle={turnLifecycle}
      captionManagedByStore={captionManagedByStore}
      chatSurfaceMode={surface.chatSurfaceMode}
      compactChatState={surface.compactChatState}
      compactMinimizeCancelSeq={surface.compactMinimizeCancelSeq}
      compactUnfoldFrom={surface.compactUnfoldFrom}
      compactInputLocked={surface.compactInputLocked}
      catLocalTextOnly={surface.catLocalTextOnly}
      composerHidden={composer.composerHidden}
      goodbyeComposerHidden={composer.goodbyeComposerHidden}
      composerDisabled={!!composer.composerDisabled || audioMessageActive}
      composerAttachments={composer.composerAttachments as ComposerAttachment[] | undefined}
      inputPlaceholder={composer.inputPlaceholder}
      rollbackDraft={composer.rollbackDraft}
      _rollbackKey={composer._rollbackKey}
      _avatarToolDeactivationKey={composer._avatarToolDeactivationKey}
      translateEnabled={extensions.translateEnabled}
      galgameModeEnabled={extensions.galgameModeEnabled}
      galgameOptions={extensions.galgameOptions as GalgameOption[] | undefined}
      galgameOptionsLoading={extensions.galgameOptionsLoading}
      choicePrompt={extensions.choicePrompt}
      theaterPresentation={extensions.theaterPresentation}
      visitBar={extensions.visitBar}
      avatarToolMenuOpenRequest={extensions.avatarToolRequests.avatarToolMenuOpenRequest}
      compactToolFanOpenRequest={extensions.avatarToolRequests.compactToolFanOpenRequest}
      compactHistoryOpenRequest={extensions.avatarToolRequests.compactHistoryOpenRequest}
      compactToolWheelRotateRequest={extensions.avatarToolRequests.compactToolWheelRotateRequest}
      compactToolWheelIndexRequest={extensions.avatarToolRequests.compactToolWheelIndexRequest}
      title={chrome.title}
      iconSrc={chrome.iconSrc}
      userName={chrome.userName}
      assistantName={chrome.assistantName}
      sendButtonLabel={chrome.sendButtonLabel}
      chatWindowAriaLabel={chrome.chatWindowAriaLabel}
      composerAttachmentsAriaLabel={chrome.composerAttachmentsAriaLabel}
      importImageButtonLabel={chrome.importImageButtonLabel}
      screenshotButtonLabel={chrome.screenshotButtonLabel}
      importImageButtonAriaLabel={chrome.importImageButtonAriaLabel}
      screenshotButtonAriaLabel={chrome.screenshotButtonAriaLabel}
      removeAttachmentButtonAriaLabel={chrome.removeAttachmentButtonAriaLabel}
      failedStatusLabel={chrome.failedStatusLabel}
      jukeboxButtonAriaLabel={chrome.jukeboxButtonAriaLabel}
      translateButtonLabel={chrome.translateButtonLabel}
      translateButtonAriaLabel={chrome.translateButtonAriaLabel}
      galgameToggleButtonLabel={chrome.galgameToggleButtonLabel}
      galgameToggleButtonAriaLabel={chrome.galgameToggleButtonAriaLabel}
      galgameLoadingLabel={chrome.galgameLoadingLabel}
      onMessageAction={handlers.onMessageAction}
      onComposerImportImage={handlers.onComposerImportImage}
      onComposerScreenshot={handlers.onComposerScreenshot}
      onComposerRemoveAttachment={handlers.onComposerRemoveAttachment}
      onComposerSubmit={handlers.onComposerSubmit}
      onTheaterSubmit={handlers.onTheaterSubmit}
      onAvatarInteraction={handlers.onAvatarInteraction}
      onAvatarToolStateChange={handlers.onAvatarToolStateChange}
      onJukeboxClick={handlers.onJukeboxClick}
      onMiniGameLaunch={handlers.onMiniGameLaunch}
      onWatchTogetherLaunch={handlers.onWatchTogetherLaunch}
      onStickerOptimisticUpdate={handlers.onStickerOptimisticUpdate}
      onStickerOptimisticDiscard={handlers.onStickerOptimisticDiscard}
      onStickerBatchSubmit={handlers.onStickerBatchSubmit}
      onOpenPowerDetail={handlers.onOpenPowerDetail}
      onTranslateToggle={handlers.onTranslateToggle}
      onGalgameModeToggle={handlers.onGalgameModeToggle}
      onGalgameOptionSelect={handlers.onGalgameOptionSelect}
      onTheaterSuggestedInputSelect={handlers.onTheaterSuggestedInputSelect}
      onTheaterEnd={handlers.onTheaterEnd}
      onChoiceSelect={handlers.onChoiceSelect}
      onVisitBarAction={handlers.onVisitBarAction}
      onCompactChatStateChange={handlers.onCompactChatStateChange}
      onCompactMinimizeRequest={handlers.onCompactMinimizeRequest}
      onCompactUnfoldPainted={handlers.onCompactUnfoldPainted}
    />
  );
});

const StoreSurfaceDispatcher = memo(function StoreSurfaceDispatcher({
  store,
  captionManagedByStore,
}: {
  store: ChatStore;
  captionManagedByStore: boolean;
}) {
  const audioGuideLocked = useGuideChatButtonLock();
  const dispatch = useChatStoreSelector(store, selectSurfaceDispatchFields, shallowEqualObject);
  const target = !dispatch.catLocalTextOnly && !dispatch.theaterActive
    ? dispatch.audioMessageTarget
    : undefined;
  const send = dispatch.onComposerAudioMessage;
  const audioComposer = useAudioMessageComposer({
    target: send ? target : undefined,
    disabled: dispatch.composerDisabled || dispatch.composerHidden || audioGuideLocked,
    send,
  });
  const audioMessageControl = send && target
    ? <AudioMessageComposer composer={audioComposer} entryMic={dispatch.isFull} />
    : null;
  const onAudioMessageActiveChange = dispatch.onAudioMessageActiveChange;
  useEffect(() => {
    onAudioMessageActiveChange?.(audioComposer.active, audioComposer.phase);
  }, [audioComposer.active, audioComposer.phase, onAudioMessageActiveChange]);

  return dispatch.isFull
    ? (
      <StoreFullChatSurfaceBridge
        store={store}
        audioMessageControl={audioMessageControl}
        audioMessageActive={audioComposer.active}
      />
    )
    : (
      <StoreCompactChatAppBridge
        store={store}
        audioMessageControl={audioMessageControl}
        audioMessageActive={audioComposer.active}
        captionManagedByStore={captionManagedByStore}
      />
    );
});

/**
 * Store-backed top-level dispatcher mounted by `mount()` / `mountWithStore()`.
 * Keeps `FullChatSurface` and `CompactChatApp` strictly isolated (red line #1)
 * and subscribes per slice without spreading the whole `ChatStoreSlices` object.
 */
export function StoreChatWindowRoot({
  store,
  legacyWindowCaptionFallback = false,
}: {
  store: ChatStore;
  legacyWindowCaptionFallback?: boolean;
}) {
  const captionManagedByStore = !legacyWindowCaptionFallback;
  const onOpenPowerDetail = useChatStoreSelector(store, selectOnOpenPowerDetail);
  const visibilityChildren = useMemo(() => (
    <>
      <StoreSurfaceDispatcher store={store} captionManagedByStore={captionManagedByStore} />
      <StoreMessageReportsHost store={store} />
      <BrowserPairing />
      <NekoTooltipLayer />
    </>
  ), [store, captionManagedByStore]);

  return (
    <PowerDetailContext.Provider value={onOpenPowerDetail}>
      <StoreScreenVisibilityHost store={store} captionManagedByStore={captionManagedByStore}>
        {visibilityChildren}
      </StoreScreenVisibilityHost>
    </PowerDetailContext.Provider>
  );
}

type CompactChatAppProps = ChatWindowProps & {
  storeCaption?: Readonly<ChatCaptionSlice> | null;
  storeTurnLifecycle?: Readonly<ChatTurnLifecycleSlice> | null;
  captionManagedByStore?: boolean;
};

function CompactChatApp({
  audioMessageControl,
  audioMessageActive = false,
  storeCaption = null,
  storeTurnLifecycle = null,
  captionManagedByStore = false,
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
  goodbyeComposerHidden = false,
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
  // 只有完整聊天窗用；聊天条上点歌的名字牌用更短的 chat.toolDrawerJukebox
  jukeboxButtonLabel: _jukeboxButtonLabel,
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
  onMiniGameLaunch,
  onWatchTogetherLaunch,
  onStickerOptimisticUpdate,
  onStickerOptimisticDiscard,
  onStickerBatchSubmit,
  onOpenPowerDetail,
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
  compactToolWheelRotateRequest = null,
  compactToolWheelIndexRequest = null,
  compactHistoryOpenRequest = null,
  onCompactChatStateChange,
  onCompactMinimizeRequest,
  onCompactUnfoldPainted,
  compactUnfoldFrom = null,
  rollbackDraft,
  _rollbackKey,
  _avatarToolDeactivationKey,
}: CompactChatAppProps) {
  const { hiddenMessageIds, isMessageHidden } = useChatScreenVisibility();
  const localAvatarToolCatalog = useLocalAvatarToolCatalog();
  const toolIconItems = localAvatarToolCatalog.registry.items;

  const [draft, setDraft] = useState('');
  const [catDraft, setCatDraft] = useState('');
  const [theaterDraft, setTheaterDraft] = useState('');
  const theaterActive = theaterPresentation.active === true;
  const visibleDraft = theaterActive ? theaterDraft : (catLocalTextOnly ? catDraft : draft);
  const guideChatButtonsLocked = useGuideChatButtonLock();
  // 「输入区被禁用」以外的锁：宿主锁住紧凑输入、新手引导、剧场。录语音消息时宿主也会把输入区标成禁用，
  // 那一项单独算（见外壳的 data-compact-locked）
  const compactEntryLockedBeyondComposer = compactInputLocked || guideChatButtonsLocked
    || (theaterActive && (theaterPresentation.sessionEnded === true
      || !['awaiting_player', 'performing'].includes(theaterPresentation.phase)));
  const compactTextEntryLocked = composerDisabled || compactEntryLockedBeyondComposer;
  const theaterReplyPending = theaterActive
    && ['loading', 'evaluating'].includes(theaterPresentation.phase);
  const theaterFreeInputHint = theaterActive && !compactTextEntryLocked
    && theaterPresentation.phase === 'awaiting_player'
    && !theaterPresentation.errorMessage
    && !(theaterPresentation.suggestedInputs ?? []).length
    ? i18n('theater.freeInputHint', 'No suggested options this time~')
    : '';
  const [avatarToolManagerOpen, setAvatarToolManagerOpen] = useState(false);
  const [avatarToolManagerAnchorRect, setAvatarToolManagerAnchorRect] = useState<AvatarToolManagerAnchorRect | null>(null);
  const appShellRef = useRef<HTMLElement | null>(null);
  const compactInputShellRef = useRef<HTMLDivElement | null>(null);
  const compactInputToolToggleRef = useRef<HTMLButtonElement | null>(null);
  // 键盘打开的：把焦点放到第一颗圆钮上
  const compactDrawerFocusFirstToolRef = useRef(false);
  const compactToggleKeyActivationRef = useRef(false);
  // compact surface 控件（毛线球、右边圆钮、玻璃空白处）的「按住拖动对话框」手势追踪。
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
  // 专用于「拖动聊天条后吞掉补发 click」的标志：拖完松手时浏览器补发的那一下不能算成点了圆钮或毛线球。
  const compactToolOriginSuppressClickRef = useRef(false);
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
  const [compactSpeechVisibleLength, setCompactSpeechVisibleLength] = useState(0);
  const [compactSpeechFallbackRevealActive, setCompactSpeechFallbackRevealActive] = useState(false);
  const [speechPlaybackState, setSpeechPlaybackState] = useState<SpeechPlaybackState | null>(null);
  const [legacyCompactCaptionState, setLegacyCompactCaptionState] = useState<Readonly<ChatCaptionSlice> | null>(null);
  const compactCaptionState = captionManagedByStore
    ? (storeCaption ?? null)
    : legacyCompactCaptionState;
  useEffect(() => {
    const resetCompactPreview = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      const streamingTurnIds = detail?.historyRestore === true && detail.conversationReset === false
        && Array.isArray(detail.streamingTurnIds) ? detail.streamingTurnIds : [];
      if (!captionManagedByStore) {
        setLegacyCompactCaptionState(current => (
          current && !current.isEnded && current.turnId && streamingTurnIds.includes(current.turnId)
            ? current
            : null
        ));
      }
      if (!streamingTurnIds.includes(compactSpeechPreviewTurnIdRef.current)) {
        compactSpeechPreviewIdRef.current = '';
        compactSpeechPreviewTextRef.current = '';
        compactSpeechPreviewTurnIdRef.current = '';
      }
      // An empty host replacement also starts a fresh conversation. Keep the
      // turn guard during ordinary snapshots, which may contain stale streams.
      // In store mode, conversation reset clears turnLifecycle directly on the store
      // so global window events never leak across isolated mountWithStore instances.
      if (!captionManagedByStore
        && (event.type === 'react-chat-window:messages-cleared'
          || detail?.conversationReset === true
          || (event.type === 'react-chat-window:set-messages'
            && Array.isArray(detail?.messages) && detail.messages.length === 0))) {
        setCompactAssistantStreamingGap(null);
      }
    };
    const events = ['react-chat-window:messages-cleared', 'react-chat-window:set-messages', 'react-chat-window:messages-replaced'];
    events.forEach(name => window.addEventListener(name, resetCompactPreview));
    return () => events.forEach(name => window.removeEventListener(name, resetCompactPreview));
  }, [captionManagedByStore]);
  const [compactAssistantStreamingGap, setCompactAssistantStreamingGap] = useState<{
    turnId: string;
    acceptStreaming: boolean;
    // `turn-ending` only seals the current sentence; `turn-end` closes the
    // whole turn. Keep those phases separate so a terminal, text-less mirror
    // turn can release the empty-state copy without exposing stale streams.
    turnEnded: boolean;
  } | null>(() => (
    captionManagedByStore && storeTurnLifecycle
      ? {
        turnId: storeTurnLifecycle.turnId,
        acceptStreaming: storeTurnLifecycle.acceptStreaming,
        turnEnded: storeTurnLifecycle.turnEnded,
      }
      : null
  ));
  useEffect(() => {
    if (!captionManagedByStore) return;
    if (!storeTurnLifecycle) {
      setCompactAssistantStreamingGap(null);
      return;
    }
    if (storeTurnLifecycle.gameClosed) {
      compactSpeechPreviewIdRef.current = '';
      compactSpeechPreviewTextRef.current = '';
      compactSpeechPreviewTurnIdRef.current = '';
    }
    setCompactAssistantStreamingGap({
      turnId: storeTurnLifecycle.turnId,
      acceptStreaming: storeTurnLifecycle.acceptStreaming,
      turnEnded: storeTurnLifecycle.turnEnded,
    });
  }, [captionManagedByStore, storeTurnLifecycle]);
  const [compactChoiceLayerPlacement, setCompactChoiceLayerPlacement] = useState<'above' | 'below'>('above');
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
  // 挂着的按钮占了哪一块（开合、排数、往哪边）：选项跟着它让
  const [compactToolbarFootprint, setCompactToolbarFootprint] = useState('');
  // 附件、挂着的按钮往哪边长：从无到有的那一刻定，开着的时候不翻
  const [compactGrowDirection, setCompactGrowDirection] = useState<CompactGrowDirection>('down');
  // 锚线下面还有多少地方（按钮挂着的时候量）
  const [compactRoomBelow, setCompactRoomBelow] = useState(Infinity);
  const compactFrameRef = useRef<HTMLDivElement | null>(null);
  const compactPointerGuardRef = useRef<CompactPointerGuard | null>(null);
  const [compactPointerGuarded, setCompactPointerGuarded] = useState(false);
  // 发送那一下：肉垫抬起来再踩下去，踩完圆钮才退回加号
  const [compactSendStamping, setCompactSendStamping] = useState(false);
  const compactSendStampTimerRef = useRef<number | null>(null);
  const [compactSendStampSeq, setCompactSendStampSeq] = useState(0);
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
  // 条和毛线球之间的收起 / 展开（拉线头，见 compactYarnFold.ts）。compactCollapsing = 条里的字、把手、
  // 小麦克风这些正藏着（往小球收的一路，和从小球放线还没放到头的一路）；历史把手按它淡出（#2）。
  // 玻璃、线、圈、球的每一帧由控制器直接写 DOM，不经 React 渲染。
  const [compactCollapsing, setCompactCollapsing] = useState(false);
  // 与 compactCollapsing 同步写入的 ref：useLayoutEffect 里 beginUnfold({ hold: true }) 虽会调
  // setCompactCollapsing(true)，但首帧渲染已排队的被动 useEffect 闭包里 compactCollapsing 仍为 false；
  // 用 ref 拦住该首帧被动 effect，避免毛线球定格在 m=1 期间提前把历史区弹开。
  const compactContentHiddenRef = useRef(false);
  const compactBallRef = useRef<HTMLButtonElement | null>(null);
  const compactBallIconRef = useRef<HTMLSpanElement | null>(null);
  const compactYarnUnderRef = useRef<SVGSVGElement | null>(null);
  const compactYarnTailRef = useRef<SVGSVGElement | null>(null);
  const compactBallHoveredRef = useRef(false);
  const onCompactMinimizeRequestRef = useRef(onCompactMinimizeRequest);
  onCompactMinimizeRequestRef.current = onCompactMinimizeRequest;
  const onCompactUnfoldPaintedRef = useRef(onCompactUnfoldPainted);
  onCompactUnfoldPaintedRef.current = onCompactUnfoldPainted;
  const compactYarnFoldRef = useRef<CompactYarnFold | null>(null);
  if (!compactYarnFoldRef.current) {
    compactYarnFoldRef.current = new CompactYarnFold({
      getElements: () => {
        const shell = compactInputShellRef.current;
        const frame = compactFrameRef.current;
        const ball = compactBallRef.current;
        const icon = compactBallIconRef.current;
        const under = compactYarnUnderRef.current;
        const tail = compactYarnTailRef.current;
        if (!shell || !frame || !ball || !icon || !under || !tail) return null;
        return { shell, frame, ball, icon, under, tail, orb: compactInputToolToggleRef.current };
      },
      desktop: () => typeof document !== 'undefined' && !!document.body?.classList.contains('electron-chat-window'),
      onFolded: () => {
        const request = onCompactMinimizeRequestRef.current;
        if (!request) return false;
        return request() !== false;
      },
      onContentHidden: (hidden) => {
        compactContentHiddenRef.current = hidden;
        setCompactCollapsing(hidden);
      },
      onUnfoldPainted: () => onCompactUnfoldPaintedRef.current?.(),
      onRollingChange: (phase) => {
        if (typeof window === 'undefined') return;
        window.dispatchEvent(new CustomEvent('neko:compact-yarn-fold-state', {
          detail: { phase },
        }));
        if (phase === 'idle') {
          window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
        }
      },
    });
  }
  const compactYarnFold = compactYarnFoldRef.current;
  const compactUnfoldHoldFallbackTimerRef = useRef<number | null>(null);
  const clearCompactUnfoldHoldFallbackTimer = useCallback(() => {
    if (compactUnfoldHoldFallbackTimerRef.current !== null) {
      window.clearTimeout(compactUnfoldHoldFallbackTimerRef.current);
      compactUnfoldHoldFallbackTimerRef.current = null;
    }
  }, []);
  useEffect(() => {
    compactYarnFold.attach();
    return () => {
      clearCompactUnfoldHoldFallbackTimer();
      compactYarnFold.dispose();
    };
  }, [compactYarnFold, clearCompactUnfoldHoldFallbackTimer]);
  useEffect(() => {
    // 关窗时宿主只藏起聊天窗、不卸 React：收到一半的条不能留到下次打开
    const onClosed = () => {
      clearCompactUnfoldHoldFallbackTimer();
      compactYarnFold.reset();
    };
    const onUnfoldResnap = () => compactYarnFold.resnapHeldUnfold();
    const onUnfoldRelease = () => {
      clearCompactUnfoldHoldFallbackTimer();
      compactYarnFold.releaseHeldUnfold();
    };
    const onCollapseHandoffState = (event: Event) => {
      const detail = (event as CustomEvent<{ pending?: boolean; reset?: boolean }>).detail;
      if (detail?.reset === true) {
        clearCompactUnfoldHoldFallbackTimer();
        compactYarnFold.reset();
        return;
      }
      compactYarnFold.setCollapseHandoffPending(detail?.pending === true);
    };
    window.addEventListener('react-chat-window:closed', onClosed);
    window.addEventListener('neko:compact-yarn-unfold-resnap', onUnfoldResnap);
    window.addEventListener('neko:compact-yarn-unfold-release', onUnfoldRelease);
    window.addEventListener('neko:compact-yarn-collapse-handoff-state', onCollapseHandoffState);
    return () => {
      window.removeEventListener('react-chat-window:closed', onClosed);
      window.removeEventListener('neko:compact-yarn-unfold-resnap', onUnfoldResnap);
      window.removeEventListener('neko:compact-yarn-unfold-release', onUnfoldRelease);
      window.removeEventListener('neko:compact-yarn-collapse-handoff-state', onCollapseHandoffState);
    };
  }, [compactYarnFold, clearCompactUnfoldHoldFallbackTimer]);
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
  const lastCompactToolWheelRotateRequestIdRef = useRef('');
  const lastCompactHistoryOpenRequestIdRef = useRef('');
  const lastTheaterDraftRestoreIdRef = useRef('');
  const lastCompactToolWheelIndexRequestIdRef = useRef('');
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
    registry: localAvatarToolCatalog.registry,
  });
  const activeAvatarToolId = avatarToolRuntime.activeToolId;
  const activeToolItem = avatarToolRuntime.activeTool;
  const clearActiveAvatarToolSelection = avatarToolRuntime.clearTool;
  const selectAvatarTool = avatarToolRuntime.selectTool;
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
    enabled: chatSurfaceMode !== 'full' && !catLocalTextOnly && !theaterPresentation.active,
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
    enabled: chatSurfaceMode !== 'full' && !catLocalTextOnly && !theaterPresentation.active,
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
    ? i18n('chat.compactHistoryHandleClose', 'Hide chat history')
    : i18n('chat.compactHistoryHandleOpen', 'Show chat history');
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
  const compactTextInputVisible = isCompactSurface && effectiveCompactChatState === 'input' && !audioMessageActive;
  const [compactInputRows, setCompactInputRows] = useState(1);
  const measureCompactInputRows = useCallback(() => {
    const input = compactInputRef.current;
    if (!input?.value) {
      setCompactInputRows(1);
      return;
    }

    const style = window.getComputedStyle(input);
    const lineHeight = parseFloat(style.lineHeight);
    if (!(lineHeight > 0)) return;
    const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    const { height } = input.style;
    const scrollTop = input.scrollTop;
    // Measure at the one-line minimum so a tall input can also shrink.
    input.style.height = '0px';
    const rows = Math.round((input.scrollHeight - padding) / lineHeight);
    input.style.height = height;
    input.scrollTop = scrollTop;
    // 能放字的宽度变了（小加号挪出来时右内边距在过渡）行数会变多：光标在末尾的话跟到最底。
    // 这一步也会被字体加载完、换字体、窗口改宽触发：人用滚轮把草稿翻上去看的时候（不在最底）不拽回来
    if (!input.hasAttribute('data-scroll-bottom')) pinCompactInputToEnd(input);
    setCompactInputRows(Math.max(1, Math.min(5, rows)));
  }, []);

  useLayoutEffect(() => {
    if (compactTextInputVisible) measureCompactInputRows();
    else setCompactInputRows(1);
  }, [compactTextInputVisible, measureCompactInputRows, visibleDraft]);

  useEffect(() => {
    const input = compactInputRef.current;
    if (!compactTextInputVisible || !input) return;
    // 比的是内容框宽度，不是 clientWidth：小加号挪出来时右侧内边距在过渡、输入框本身宽度不变，
    // clientWidth（含内边距）不变，但能放字的宽度变了，要跟着重量行数
    let width = -1;
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver((entries) => {
      const next = entries[entries.length - 1]?.contentRect.width ?? input.clientWidth;
      if (next === width) return;
      width = next;
      measureCompactInputRows();
    });
    observer?.observe(input);
    document.fonts?.addEventListener('loadingdone', measureCompactInputRows);
    window.addEventListener('neko:chat-font-preset-changed', measureCompactInputRows);
    return () => {
      observer?.disconnect();
      document.fonts?.removeEventListener('loadingdone', measureCompactInputRows);
      window.removeEventListener('neko:chat-font-preset-changed', measureCompactInputRows);
    };
  }, [compactTextInputVisible, measureCompactInputRows]);

  useEffect(() => {
    const shell = compactInputShellRef.current;
    if (!isCompactSurface || !shell || typeof ResizeObserver === 'undefined') return;
    let height = shell.offsetHeight;
    const observer = new ResizeObserver(() => {
      if (shell.offsetHeight === height) return;
      height = shell.offsetHeight;
      window.dispatchEvent(new CustomEvent('neko:compact-surface-height-change', { detail: { height } }));
    });
    observer.observe(shell, { box: 'border-box' });
    return () => observer.disconnect();
  }, [isCompactSurface]);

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
  // 从小球展开（minimized → compact）：条从小球的样子开始放线。用 useLayoutEffect：第一帧绘制前就摆成小球的样子，
  // 不会先闪一下整条。宿主在换回条之前把小球钉在原地（compactUnfoldFrom），条画好第一帧后回调它拿掉。
  // 离开 compact（收成了小球、切到 full、关窗）时把控制器复位，什么都不留。
  useLayoutEffect(() => {
    const prev = prevChatSurfaceModeRef.current;
    prevChatSurfaceModeRef.current = chatSurfaceMode;
    const desktopHandoff = typeof window !== 'undefined'
      ? (window as unknown as {
          __nekoDesktopCompactBallHandoff?: { shouldHoldUnfold?: () => boolean };
        }).__nekoDesktopCompactBallHandoff
      : null;
    const holdUnfold = chatSurfaceMode === 'compact' && prev === 'minimized'
      && !!desktopHandoff?.shouldHoldUnfold?.();
    // 重新进入 compact（从 minimized 或 full）时消费历史区重开请求（折叠时 persist:false 记下的）。
    // 不限于 minimized→compact——经公开 setChatSurfaceMode 的 minimized→full→compact 间接恢复也要重开，
    // 否则历史区该开没开、而偏好其实仍是开（Codex P2）。ref 仅在「带历史区折叠」时置位，无请求不触发。
    // 注意用 prev!=='compact' 而非裸 mode==='compact'：折叠点击当帧 mode 仍是 compact，裸判会立即把刚
    // 关掉的历史区又开回来。桌面端 holdUnfold 交接期间留待放线到 openM（compactCollapsing 转 false）再打开，
    // 避免隐藏窗口稳帧阶段历史区提前弹入。
    if (chatSurfaceMode === 'compact' && prev !== 'compact'
      && !holdUnfold
      && compactHistoryReopenAfterRestoreRef.current) {
      compactHistoryReopenAfterRestoreRef.current = false;
      openCompactExportHistory({ persist: false }); // restore 重开不持久化：manual-open OPEN_KEY 本就 true（幂等），教程临时展开不变成偏好
    }
    if (chatSurfaceMode !== 'compact') {
      clearCompactUnfoldHoldFallbackTimer();
      compactYarnFold.reset();
      return;
    }
    if (prev === 'minimized') {
      clearCompactUnfoldHoldFallbackTimer();
      if (holdUnfold) {
        compactYarnFold.beginUnfold(
          compactUnfoldFrom ? [compactUnfoldFrom.x, compactUnfoldFrom.y] : null,
          { hold: true },
        );
        compactUnfoldHoldFallbackTimerRef.current = window.setTimeout(() => {
          compactUnfoldHoldFallbackTimerRef.current = null;
          compactYarnFold.releaseHeldUnfold();
        }, 650);
      } else {
        compactYarnFold.beginUnfold(compactUnfoldFrom ? [compactUnfoldFrom.x, compactUnfoldFrom.y] : null);
      }
    }
    // compactUnfoldFrom 只在模式变化的这一刻读：它跟着同一次渲染进来
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatSurfaceMode, openCompactExportHistory, compactYarnFold, clearCompactUnfoldHoldFallbackTimer]);
  // 往小球收到一半又点回来（条没收成小球），或桌面端 holdUnfold 放线到 openM 后：折叠时临时关掉的历史区照旧开回来
  useEffect(() => {
    if (
      compactCollapsing
      || compactContentHiddenRef.current
      || chatSurfaceMode !== 'compact'
      || !compactHistoryReopenAfterRestoreRef.current
    ) return;
    compactHistoryReopenAfterRestoreRef.current = false;
    openCompactExportHistory({ persist: false });
  }, [compactCollapsing, chatSurfaceMode, openCompactExportHistory]);
  // 收成小球（mode→minimized）后复位 compactCollapsing：此刻条已随 isCompactSurface 卸载，只为下次恢复干净。
  useEffect(() => {
    if (chatSurfaceMode === 'minimized' && compactCollapsing) {
      compactContentHiddenRef.current = false;
      setCompactCollapsing(false);
    }
  }, [chatSurfaceMode, compactCollapsing]);
  // host 折叠取消序号变化 = 宿主取消了一次收起（如关窗）。host 关窗只隐藏 overlay、React 树与 state 存活；
  // 重开时该 prop 携新值到达：条回到展开的样子，并恢复折叠时临时关掉的历史区（Codex P2）。
  useLayoutEffect(() => {
    if (compactMinimizeCancelSeq === prevCompactMinimizeCancelSeqRef.current) return;
    prevCompactMinimizeCancelSeqRef.current = compactMinimizeCancelSeq;
    clearCompactUnfoldHoldFallbackTimer();
    compactYarnFold.reset();
    compactContentHiddenRef.current = false;
    setCompactCollapsing(false);
    if (compactHistoryReopenAfterRestoreRef.current) {
      compactHistoryReopenAfterRestoreRef.current = false;
      openCompactExportHistory({ persist: false }); // restore 重开不持久化：manual-open OPEN_KEY 本就 true（幂等），教程临时展开不变成偏好
    }
  }, [compactMinimizeCancelSeq, openCompactExportHistory, compactYarnFold, clearCompactUnfoldHoldFallbackTimer]);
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
  const compactRichCompanionSameTurnAsCaption = !!compactMessagePreviewFromMessages?.turnId
    && !!compactCaptionPreview?.turnId
    && compactMessagePreviewFromMessages.turnId === compactCaptionPreview.turnId;
  const compactCaptionTurnEnded = !!compactCaptionState?.isTurnEnded
    || (!!compactCaptionPreview?.turnId
      && compactAssistantStreamingGap?.turnId === compactCaptionPreview.turnId
      && compactAssistantStreamingGap?.turnEnded === true);
  const compactPreferRichCompanionOverEndedCaption = !!compactMessagePreviewFromMessages?.isRichCompanion
    && (
      !compactCaptionPreview
      || (
        !compactCaptionPreview.isStreaming
        && (!compactRichCompanionSameTurnAsCaption || compactCaptionTurnEnded)
      )
    );
  const compactMessagePreview = theaterActive
    ? null
    : compactPreferRichCompanionOverEndedCaption
      ? compactMessagePreviewFromMessages
      : (compactCaptionPreview || compactMessagePreviewFromMessages);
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
    && (
      (!!compactSpeechPreviewTurnIdRef.current
        && compactSpeechPreviewTurnIdRef.current === compactAssistantStreamingGap.turnId)
      || (!!compactCaptionPreview?.turnId
        && compactCaptionPreview.turnId === compactAssistantStreamingGap.turnId)
    );
  const compactRichCompanionBypassesEndedGap = !!compactMessagePreview?.isRichCompanion
    && !!compactAssistantStreamingGap?.turnEnded;
  const compactSuppressAssistantFallback = !!compactAssistantStreamingGap
    && !compactPreviewMatchesStreamingGap
    && !compactPreservedSpeechMatchesEndingGap
    && !compactRichCompanionBypassesEndedGap;
  const compactRestoreEmptyStateAfterTurnEnd = compactSuppressAssistantFallback
    && compactAssistantStreamingGap.turnEnded;
  const compactPreservedSpeechCaptionCleared = captionManagedByStore
    && !storeCaption
    && compactSpeechPreviewIdRef.current.startsWith('compact-caption:');
  const compactPreservedSpeechActive = !theaterActive
    && !compactMessagePreview
    && !compactSuppressAssistantFallback
    && !compactPreservedSpeechCaptionCleared
    && !!compactSpeechPreviewIdRef.current
    && !hiddenMessageIds.has(compactSpeechPreviewIdRef.current)
    && !!compactSpeechPreviewTextRef.current;
  const compactSpeechModeActive = compactPreservedSpeechActive
    || (!compactSuppressAssistantFallback
    && !!compactMessagePreview?.isAssistant
    && !!compactMessagePreview?.messageId
    && !compactMessagePreview.isGuide
    && !compactMessagePreview.isRichCompanion
    && (
      compactMessagePreview.isStreaming
      || compactSpeechPreviewIdRef.current === compactMessagePreview.messageId
    ));
  const compactSpeechPreservedText = (compactSpeechModeActive && !compactMessagePreview?.isStreaming)
    ? compactSpeechPreviewTextRef.current
    : '';
  const compactEmptyStateText = guideChatButtonsLocked || goodbyeComposerHidden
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
  const [compactPreviewTextVisible, setCompactPreviewTextVisible] = useState(
    compactPreviewIsStreaming ? '' : compactPreviewText,
  );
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
      if (!isCompactSurface || compactMessagePreview?.isGuide || compactMessagePreview?.isRichCompanion) {
        return compactPreviewText;
      }
      // An empty prefix is the first frame of the reveal.
      return compactPreviewText.startsWith(compactPreviewTextVisible) ? compactPreviewTextVisible : '';
    }
    const visibleLength = Math.min(compactPreviewText.length, compactSpeechVisibleLength);
    if (visibleLength <= 0) {
      return '';
    }
    return compactPreviewText.slice(0, visibleLength);
  }, [
    compactMessagePreview?.isGuide,
    compactMessagePreview?.isRichCompanion,
    compactPreviewIsStreaming,
    compactSpeechVisibleLength,
    compactPreviewText,
    compactPreviewTextVisible,
    isCompactSurface,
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

  useEffect(() => {
    draftRef.current = visibleDraft;
  }, [visibleDraft]);

  // 等她回复：发出去时记下当时条上是哪一轮（baselineTurn）。
  // settled：等不到了（超时、这一轮她没出声就结束）——三个点收掉，但发送前那一轮的旧话照样不回来，换了新的一轮才清掉。
  // id：这一次发送的编号，标「已停」时跟着保留，宿主晚到的发送结果按它认是不是同一次
  const [compactAwaitingReply, setCompactAwaitingReply] = useState<{ id: number; baselineTurn: string; since: number; settled?: boolean; watch?: boolean } | null>(null);
  const compactAwaitingReplySeqRef = useRef(0);
  useEffect(() => {
    // Only an unpaired watch request ends at the setup panel instead of opening a turn.
    const settleWatch = () => setCompactAwaitingReply(current => current?.watch ? null : current);
    window.addEventListener('neko:browser-pairing-prompt', settleWatch);
    return () => window.removeEventListener('neko:browser-pairing-prompt', settleWatch);
  }, []);
  // 等不到她回了，条上还是发送前那一轮：旧话不回来，显示平时没话时的提示
  const compactSpeechHidesOldTurn = !!compactAwaitingReply?.settled
    && getCompactPreviewTurnKey(compactMessagePreview) === compactAwaitingReply.baselineTurn;

  useReplyTailPresentation(
    messages,
    chatSurfaceMode === 'compact',
    // 旧话藏起来时条上没有她那一轮的字幕：不认领，迟到的回复尾巴走历史里的原消息
    compactSpeechHidesOldTurn ? undefined : compactMessagePreview?.turnId,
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
    // Store-managed instances consume caption + turn lifecycle strictly from their
    // own ChatStore so global window turn/caption/game events never leak across
    // sibling mountWithStore trees; legacy mount() retains window fallback below.
    if (captionManagedByStore) {
      return undefined;
    }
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
      setLegacyCompactCaptionState(current => (
        current?.turnId === turnId ? current : null
      ));
      setCompactAssistantStreamingGap({
        turnId,
        acceptStreaming: true,
        turnEnded: false,
      });
    };
    const settleCompactCaption = (turnId: string, isTurnEnded: boolean) => {
      setLegacyCompactCaptionState(current => (
        current?.turnId === turnId
          ? {
            ...current,
            isEnded: true,
            isTurnEnded: current.isTurnEnded || isTurnEnded,
          }
          : current
      ));
    };
    const handleAssistantTurnEnding = (event: Event) => {
      const detail = (event as CustomEvent).detail as Record<string, unknown> | undefined;
      const turnId = detail?.turnId ? String(detail.turnId) : `assistant-gap-ended-${Date.now()}`;
      settleCompactCaption(turnId, false);
      setCompactAssistantStreamingGap({
        turnId,
        acceptStreaming: false,
        turnEnded: false,
      });
    };
    const handleAssistantTurnEnd = (event: Event) => {
      const detail = (event as CustomEvent).detail as Record<string, unknown> | undefined;
      const turnId = detail?.turnId ? String(detail.turnId) : `assistant-gap-ended-${Date.now()}`;
      settleCompactCaption(turnId, true);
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
      setLegacyCompactCaptionState(null);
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
      const isReplay = detail?.__replay === true;
      const isEnded = isReplay && detail?.isEnded === true;
      const isTurnEnded = isEnded && detail?.isTurnEnded === true;
      setLegacyCompactCaptionState(current => applyChatCaptionUpdate(current, {
        turnId,
        segmentId: explicitSegmentId || null,
        text,
        isEnded,
        isTurnEnded,
      }));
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
  }, [captionManagedByStore]);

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
    } else if (
      captionManagedByStore
      && !storeCaption
      && compactSpeechPreviewIdRef.current.startsWith('compact-caption:')
    ) {
      compactSpeechPreviewIdRef.current = '';
      compactSpeechPreviewTextRef.current = '';
      compactSpeechPreviewTurnIdRef.current = '';
    } else if (compactSpeechPreviewIdRef.current && (
      compactMessagePreview?.messageId
      && compactSpeechPreviewIdRef.current !== compactMessagePreview.messageId
    )) {
      compactSpeechPreviewIdRef.current = '';
      compactSpeechPreviewTextRef.current = '';
      compactSpeechPreviewTurnIdRef.current = '';
    }
  }, [
    captionManagedByStore,
    compactMessagePreview?.fullText,
    compactMessagePreview?.isAssistant,
    compactMessagePreview?.isGuide,
    compactMessagePreview?.isStreaming,
    compactMessagePreview?.messageId,
    compactMessagePreview?.text,
    compactMessagePreview?.turnId,
    storeCaption,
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

  const refreshCompactStackPlacement = useCompactStackPlacement({
    enabled: isCompactSurface,
    shellRef: compactInputShellRef,
    frameRef: compactFrameRef,
  });

  useEffect(() => {
    if (!isCompactSurface) return;
    if (!compactChoiceLayerOpen) return;

    const shellNode = compactInputShellRef.current;
    const layerNode = compactChoiceLayerRef.current;
    if (!shellNode || !layerNode) return;

    const gap = 16;
    let frameId: number | null = null;

    const syncChoiceLayerSurfaceVars = (
      surfaceRect: { left: number; top: number; width: number; height: number },
      layerNode: HTMLElement,
    ) => {
      layerNode.style.setProperty('--compact-choice-surface-left', `${surfaceRect.left}px`);
      layerNode.style.setProperty('--compact-choice-surface-top', `${surfaceRect.top}px`);
      layerNode.style.setProperty('--compact-choice-surface-width', `${Math.max(1, surfaceRect.width)}px`);
      layerNode.style.setProperty('--compact-choice-surface-height', `${Math.max(1, surfaceRect.height)}px`);
    };

    const getDesktopCompactLayout = (event?: Event) => {
      const eventDetail = event instanceof CustomEvent ? event.detail : null;
      if (eventDetail && typeof eventDetail === 'object') {
        return eventDetail as DesktopCompactChoicePlacementLayout;
      }
      return (window as typeof window & {
        __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
      }).__nekoDesktopCompactLayout;
    };

    const getDesktopLayoutSurfaceRect = (layout?: DesktopCompactChoicePlacementLayout | null) => {
      const surface = layout?.surface;
      const left = Number(surface?.left);
      const top = Number(surface?.top);
      const width = Number(surface?.width);
      const height = Number(surface?.height);
      if (
        !Number.isFinite(left)
        || !Number.isFinite(top)
        || !Number.isFinite(width)
        || !Number.isFinite(height)
        || width <= 0
        || height <= 0
      ) {
        return null;
      }
      return {
        left,
        top,
        right: left + width,
        bottom: top + height,
        width,
        height,
      };
    };

    const syncChoiceLayerSurfaceVarsFromDesktopLayout = (layout?: DesktopCompactChoicePlacementLayout | null) => {
      const nextLayerNode = compactChoiceLayerRef.current;
      if (!nextLayerNode) return false;
      const surfaceRect = getDesktopLayoutSurfaceRect(layout ?? getDesktopCompactLayout());
      if (!surfaceRect) return false;
      syncChoiceLayerSurfaceVars(surfaceRect, nextLayerNode);
      return true;
    };

    const getDesktopPlacementSpace = (surfaceRect: { top: number; height: number }) => {
      const layout = (window as typeof window & {
        __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
      }).__nekoDesktopCompactLayout;
      const windowBounds = layout?.windowBounds;
      const workArea = layout?.workArea;
      const windowY = Number(windowBounds?.y);
      const workAreaY = Number(workArea?.y);
      const workAreaHeight = Number(workArea?.height);
      if (
        !Number.isFinite(windowY)
        || !Number.isFinite(workAreaY)
        || !Number.isFinite(workAreaHeight)
        || workAreaHeight <= 0
      ) {
        return null;
      }

      const layoutSurfaceTop = Number(layout?.surface?.top);
      const layoutSurfaceHeight = Number(layout?.surface?.height);
      const measuredTop = Number.isFinite(surfaceRect.top) ? surfaceRect.top : layoutSurfaceTop;
      const measuredHeight = Number.isFinite(surfaceRect.height) && surfaceRect.height > 0
        ? surfaceRect.height
        : layoutSurfaceHeight;
      const surfaceScreenTop = windowY + (Number.isFinite(measuredTop) ? measuredTop : 0);
      const surfaceScreenBottom = surfaceScreenTop
        + (Number.isFinite(measuredHeight) && measuredHeight > 0 ? measuredHeight : Math.max(1, surfaceRect.height));
      const workAreaBottom = workAreaY + workAreaHeight;
      return {
        availableAbove: Math.max(0, surfaceScreenTop - workAreaY),
        availableBelow: Math.max(0, workAreaBottom - surfaceScreenBottom),
      };
    };

    // 选项贴着玻璃：玻璃往下长了（附件）就贴着玻璃的底边；在上方时要让开上沿那行小字。
    // 挂着的按钮和选项抢同一侧时，按钮贴着条（它们连在毛线球上），选项排在按钮外面
    const unionWithGlass = (rect: { left: number; top: number; width: number; height: number }) => {
      let top = rect.top;
      let bottom = rect.top + rect.height;
      const frameRect = compactFrameRef.current?.getBoundingClientRect();
      if (frameRect && frameRect.height > 0) {
        top = Math.min(top, frameRect.top);
        bottom = Math.max(bottom, frameRect.bottom);
      }
      const hangers = compactInputShellRef.current
        ?.querySelector<HTMLElement>('.compact-input-tool-drawer[data-compact-input-tool-drawer-open="true"]');
      const hangersRect = hangers?.getBoundingClientRect();
      const hangDown = hangers?.getAttribute('data-compact-input-tool-drawer-direction') === 'down';
      if (hangersRect && hangersRect.height > 0) {
        if (hangDown) bottom = Math.max(bottom, hangersRect.bottom);
        else top = Math.min(top, hangersRect.top);
      }
      compactChoiceLayerRef.current?.toggleAttribute('data-compact-choice-beside-buttons', hangDown);
      const speechNode = compactSpeechRef.current;
      if (speechNode?.getAttribute('data-speech-position') === 'ticker') {
        const labelRect = speechNode.querySelector('.compact-chat-speech-label')?.getBoundingClientRect();
        if (labelRect && labelRect.height > 0) top = Math.min(top, labelRect.top);
      }
      return { left: rect.left, top, width: rect.width, height: bottom - top, right: rect.left + rect.width, bottom };
    };

    const updatePlacement = (desktopLayoutOverride?: DesktopCompactChoicePlacementLayout | null) => {
      const nextShellNode = compactInputShellRef.current;
      const nextLayerNode = compactChoiceLayerRef.current;
      if (!nextShellNode || !nextLayerNode) return;

      const desktopLayout = desktopLayoutOverride ?? getDesktopCompactLayout();
      const desktopForcedPlacement = desktopLayout?.compactChoicePlacement;
      const shellRect = nextShellNode.getBoundingClientRect();
      const desktopLayoutSurfaceRect = getDesktopLayoutSurfaceRect(desktopLayout);
      const surfaceRect = unionWithGlass(desktopLayoutSurfaceRect ?? shellRect);
      syncChoiceLayerSurfaceVars(surfaceRect, nextLayerNode);
      const layerRect = nextLayerNode.getBoundingClientRect();
      const layerHeight = Math.max(layerRect.height, nextLayerNode.scrollHeight);
      const viewportHeight = window.visualViewport?.height ?? window.innerHeight;
      const desktopSpace = getDesktopPlacementSpace(surfaceRect);
      const availableBelow = desktopSpace?.availableBelow ?? Math.max(0, viewportHeight - surfaceRect.bottom);
      const availableAbove = desktopSpace?.availableAbove ?? Math.max(0, surfaceRect.top);
      const visitLayerNode = compactVisitLayerRef.current;
      const measuredVisitReserve = visitBarVisible && visitLayerNode
        ? Math.ceil(Math.max(visitLayerNode.getBoundingClientRect().height, visitLayerNode.scrollHeight)) + 22
        : 0;
      const cssVisitReserve = Number.parseFloat(window.getComputedStyle(document.documentElement)
        .getPropertyValue('--compact-visit-layer-reserved-block-size')) || 0;
      const visitReserve = visitBarVisible ? Math.max(measuredVisitReserve, cssVisitReserve) : 0;
      const requiredBelow = layerHeight + gap;
      const requiredAbove = layerHeight + gap + visitReserve;
      const setAvailableBlockSize = (placement: 'above' | 'below') => {
        const available = placement === 'above'
          ? availableAbove - gap - visitReserve
          : availableBelow - gap;
        nextLayerNode.style.setProperty('--compact-choice-available-block-size', `${Math.max(0, Math.floor(available))}px`);
      };
      // 选项在上方时，历史整体让到选项上面；历史到了条下方、选项也在下方时，让到选项下面。
      // 桌面壳指定位置和自己判断的两条路都要写
      const setStackReserve = (placement: 'above' | 'below') => {
        const reserve = `${Math.ceil(layerHeight) + 12}px`;
        document.documentElement.style.setProperty('--compact-choice-above-reserve', placement === 'above' ? reserve : '0px');
        document.documentElement.style.setProperty('--compact-choice-below-reserve', placement === 'below' ? reserve : '0px');
        refreshCompactStackPlacement();
      };
      if (desktopForcedPlacement === 'above' || desktopForcedPlacement === 'below') {
        setAvailableBlockSize(desktopForcedPlacement);
        setStackReserve(desktopForcedPlacement);
        setCompactChoiceLayerPlacement(current => (current === desktopForcedPlacement ? current : desktopForcedPlacement));
        return;
      }
      // 优先在条的下方；下方放不下才到上方（夹在条和历史之间）。带迟滞，在边界上不来回翻
      setCompactChoiceLayerPlacement((current) => {
        const placement = chooseCompactChoicePlacement({
          current,
          availableBelow,
          availableAbove,
          requiredBelow,
          requiredAbove,
          hysteresis: COMPACT_CHOICE_PLACEMENT_HYSTERESIS,
        });
        setAvailableBlockSize(placement);
        setStackReserve(placement);
        return placement;
      });
    };

    let scheduledDesktopLayoutOverride: DesktopCompactChoicePlacementLayout | null | undefined;
    const schedulePlacementUpdate = () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      frameId = window.requestAnimationFrame(() => {
        frameId = null;
        const desktopLayoutOverride = scheduledDesktopLayoutOverride;
        scheduledDesktopLayoutOverride = undefined;
        updatePlacement(desktopLayoutOverride);
      });
    };
    const schedulePlacementUpdateWithDesktopLayout = (layout?: DesktopCompactChoicePlacementLayout | null) => {
      scheduledDesktopLayoutOverride = layout;
      schedulePlacementUpdate();
    };

    syncChoiceLayerSurfaceVarsFromDesktopLayout();
    schedulePlacementUpdate();

    const visualViewport = window.visualViewport;
    const handleDesktopCompactLayoutChange = (event: Event) => {
      const layout = getDesktopCompactLayout(event);
      syncChoiceLayerSurfaceVarsFromDesktopLayout(layout);
      schedulePlacementUpdateWithDesktopLayout(layout);
    };
    window.addEventListener('resize', schedulePlacementUpdate);
    window.addEventListener('neko:compact-surface-layout-change', schedulePlacementUpdate);
    window.addEventListener('neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange);
    visualViewport?.addEventListener('resize', schedulePlacementUpdate);
    visualViewport?.addEventListener('scroll', schedulePlacementUpdate);

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => {
        schedulePlacementUpdate();
      });
      observer.observe(shellNode);
      observer.observe(layerNode);
      // 玻璃往下长（附件）时外框不变高，要看玻璃本身
      if (compactFrameRef.current) observer.observe(compactFrameRef.current);
      // 她那一行在条外面（上沿小字）展开、收起时，外框和玻璃都不变：要看那一行自己，选项在上方时跟着让开
      const speechNode = compactSpeechRef.current;
      if (speechNode) {
        observer.observe(speechNode);
        const speechLabel = speechNode.querySelector('.compact-chat-speech-label');
        if (speechLabel) observer.observe(speechLabel);
      }
      const visitLayerNode = compactVisitLayerRef.current;
      if (visitBarVisible && visitLayerNode) observer.observe(visitLayerNode);
    }

    return () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      window.removeEventListener('resize', schedulePlacementUpdate);
      window.removeEventListener('neko:compact-surface-layout-change', schedulePlacementUpdate);
      window.removeEventListener('neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange);
      visualViewport?.removeEventListener('resize', schedulePlacementUpdate);
      visualViewport?.removeEventListener('scroll', schedulePlacementUpdate);
      observer?.disconnect();
      document.documentElement.style.removeProperty('--compact-choice-above-reserve');
      document.documentElement.style.removeProperty('--compact-choice-below-reserve');
      refreshCompactStackPlacement();
    };
    // 挂着的按钮开合、多一排少一排、换了边：选项跟着让
  }, [compactChoiceLayerOpen, compactToolbarFootprint, galgameOptions.length, galgameOptionsLoading, isCompactSurface, choicePrompt, refreshCompactStackPlacement, visitBarVisible]);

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
      refreshCompactStackPlacement();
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
      refreshCompactStackPlacement();
    };
  }, [isCompactSurface, refreshCompactStackPlacement, visitBarVisible]);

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

  // 拖动时还要看样式表此刻按剩下的空间封到多高：不然拖到看不见的高度，往回拖会先空拖一段。
  // 只管拖动，不写进 slot 变量：条挪开以后要能恢复成原来的高度
  const getCompactHistoryDragMaxHeight = useCallback(() => Math.max(
    COMPACT_HISTORY_SLOT_MIN_HEIGHT,
    Math.min(
      getCompactHistorySlotMaxHeight(),
      getCompactHistoryVisibleCap() - (theaterActive ? COMPACT_THEATER_HISTORY_CHROME_RESERVE : COMPACT_HISTORY_SLOT_CHROME_RESERVE),
    ),
  ), [getCompactHistorySlotMaxHeight, theaterActive]);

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
    const startHeight = Math.min(getCompactHistoryStartHeight(), getCompactHistoryDragMaxHeight());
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
  }, [compactHistorySlotHeight, dispatchCompactHistoryResizeRequest, getClampedCompactHistorySlotHeight, getCompactHistoryDragMaxHeight, getCompactHistoryStartHeight, isCompactSurface]);

  const handleCompactHistoryResizePointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactHistoryResizeStateRef.current;
    if (!resizeState || resizeState.pointerId !== event.pointerId) return;
    event.preventDefault();
    event.stopPropagation();
    // bar 在堆砌区顶部：上拖（deltaY < 0）增高，下拖减高。
    const pointerY = getCompactHistoryResizePointerY(event);
    const deltaY = pointerY - resizeState.startPointerY;
    const rawHeight = resizeState.startHeight - deltaY;
    const maxHeight = getCompactHistoryDragMaxHeight();
    const nextHeight = Math.min(getClampedCompactHistorySlotHeight(rawHeight), maxHeight);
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
  }, [applyCompactHistorySlotHeightVar, getClampedCompactHistorySlotHeight, getCompactHistoryDragMaxHeight]);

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

  useEffect(() => {
    if (!isCompactSurface) return;
    const frameId = window.requestAnimationFrame(() => {
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-change'));
    });
    return () => window.cancelAnimationFrame(frameId);
  }, [
    activeAvatarToolId,
    compactGrowDirection,
    compactToolDrawerOpen,
    effectiveCompactChatState,
    isCompactSurface,
  ]);

  // 玻璃往上、往下长高的整段过渡里，可点的范围跟着变：节流着让宿主重新收集上报的矩形（桌面端靠它判断哪里能点）。
  useEffect(() => {
    const frame = compactFrameRef.current;
    if (!isCompactSurface || !frame || typeof ResizeObserver === 'undefined') return undefined;
    let lastAt = 0;
    let trailingTimer = 0;
    const refresh = () => {
      lastAt = Date.now();
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    };
    const observer = new ResizeObserver(() => {
      const elapsed = Date.now() - lastAt;
      if (elapsed >= COMPACT_GEOMETRY_REFRESH_THROTTLE_MS) {
        refresh();
        return;
      }
      if (trailingTimer) return;
      trailingTimer = window.setTimeout(() => {
        trailingTimer = 0;
        refresh();
      }, COMPACT_GEOMETRY_REFRESH_THROTTLE_MS - elapsed);
    });
    observer.observe(frame);
    // 她那一行在条外面（上沿小字）展开、收起时外框和玻璃都不变：也要盯着它
    const speechNode = compactSpeechRef.current;
    if (speechNode) observer.observe(speechNode);
    return () => {
      observer.disconnect();
      if (trailingTimer) window.clearTimeout(trailingTimer);
    };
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

  // 附件从无到有的那一刻定往哪边长（按钮挂着时跟着按钮，不翻）。从 0 算起：从完整模式切过来时紧凑条是带着附件新挂上的，挂上那一下也要量
  const previousCompactAttachmentCountRef = useRef(0);
  useLayoutEffect(() => {
    const previous = previousCompactAttachmentCountRef.current;
    previousCompactAttachmentCountRef.current = composerAttachments.length;
    if (previous > 0 || composerAttachments.length === 0 || compactToolDrawerOpenRef.current) return;
    setCompactGrowDirection(chooseCompactGrowDirection(measureCompactSpaceBelow(), COMPACT_ATTACHMENT_ROW_HEIGHT));
  }, [composerAttachments.length, measureCompactSpaceBelow]);

  // ── compact surface 控件「按住拖动对话框」手势 ────────────────────────────
  // 在 toggle / fan 中心 / 毛球 / 胶囊按下后移动超阈值 → 把 surface
  // 拖拽交给宿主（web: app-react-chat-window / Electron: preload-chat-react.js）经
  // neko:compact-surface-drag-grab 接管。
  // 点按（无移动）语义保持原样：toggle 展开/关闭，fan 原点收起，毛球折叠，胶囊进入 input，
  // textarea、input 与 contenteditable 正常聚焦/选择。文本编辑控件中的指针移动始终留给光标与文本选择，
  // 不能被父层冒泡的 pointer 事件重新解释为窗口拖拽。
  // 用 compactToolOriginSuppressClickRef 抑制拖动后补发的 click。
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
    // 一直 armed 到那次 click 被消费（或下次按下清零）——不能用定时器，慢速拖拽
    // 往往远超任何固定时长，定时器会在 release click 之前清掉、导致拖完圆钮被误开关。
    compactToolOriginSuppressClickRef.current = true;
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
  }, [dispatchCompactToolOriginDragMove]);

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
    // 松手不一定落回球上（拖出去松、被挡住）：在这里也把条里的球松开，不然一直捏扁、动画也停不下来
    compactYarnFoldRef.current?.press(false);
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
    // 任务栏上松手（pointerup 到不了窗口）、被新的按下替掉、卸载：条里的球也松开
    compactYarnFoldRef.current?.press(false);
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
    // 附件那一行在玻璃里：在缩略图上按下、横着滑是翻看附件（触屏尤其如此），不是拖动聊天条
    if (eventTarget?.closest('.composer-attachment-viewport')) return;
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

  const scheduleCompactInputCollapse = useCallback(() => {
    window.setTimeout(() => {
      collapseCompactInputIfEmpty();
    }, 0);
  }, [collapseCompactInputIfEmpty]);

  const windowBlurCollapseTimerRef = useRef(0);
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
      // 圆钮放出来了：这一下归它们（见它们自己那段 Esc），不同时把输入态收回
      if (compactToolDrawerOpenRef.current) return;
      scheduleForcedCompactInputCollapse();
    };

    const handleWindowBlur = () => {
      if (document.querySelector('.click-guide-layer.click-guide-native')) return;
      if (windowBlurCollapseTimerRef.current) {
        window.clearTimeout(windowBlurCollapseTimerRef.current);
      }
      // Next tick, not a grace period. Leaving the app reports hasFocus false.
      // Moving into a history-card iframe blurs this window while the document
      // still has focus, and that must not fold the input.
      windowBlurCollapseTimerRef.current = window.setTimeout(() => {
        windowBlurCollapseTimerRef.current = 0;
        if (document.hasFocus()) return;
        collapseCompactInputIfEmpty({ ignoreFocusedShell: true });
      }, 0);
    };

    window.addEventListener('blur', handleWindowBlur);
    document.addEventListener('pointerdown', handlePointerDown, true);
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      if (windowBlurCollapseTimerRef.current) {
        window.clearTimeout(windowBlurCollapseTimerRef.current);
        windowBlurCollapseTimerRef.current = 0;
      }
      window.removeEventListener('blur', handleWindowBlur);
      document.removeEventListener('pointerdown', handlePointerDown, true);
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [collapseCompactInputIfEmpty, effectiveCompactChatState, isCompactSurface, scheduleForcedCompactInputCollapse]);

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
    if (!catLocalTextOnly) return;
    closeCompactToolDrawer();
    setAvatarToolManagerOpen(false);
    setCompactExportControlsOpen(false);
    setCompactExportPreviewOpen(false);
    clearActiveAvatarToolSelection();
  }, [catLocalTextOnly, clearActiveAvatarToolSelection, closeCompactToolDrawer]);

  useEffect(() => {
    if (!catLocalTextOnly) setCatDraft('');
  }, [catLocalTextOnly]);

  useEffect(() => {
    if (!isCompactSurface) return;

    const handleDesktopCompactPointerOutside = () => {
      if (document.querySelector('.click-guide-layer.click-guide-native')) return;
      // 圆钮是聊天条的一部分，点外面不收；空着的输入态照旧收回
      collapseCompactInputIfEmpty({ ignoreFocusedShell: true });
    };

    window.addEventListener('neko:desktop-compact-pointer-outside', handleDesktopCompactPointerOutside);
    return () => {
      window.removeEventListener('neko:desktop-compact-pointer-outside', handleDesktopCompactPointerOutside);
    };
  }, [
    collapseCompactInputIfEmpty,
    isCompactSurface,
  ]);

  useEffect(() => {
    if (!isCompactSurface) {
      setCompactPreviewTextVisible(compactPreviewText);
      previousCompactPreviewTextRef.current = compactPreviewText;
      return;
    }

    if (compactMessagePreview?.isGuide || compactMessagePreview?.isRichCompanion) {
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
  }, [compactMessagePreview?.isGuide, compactMessagePreview?.isRichCompanion, compactPreviewText, isCompactSurface]);

  useEffect(() => {
    if (!isCompactSurface) return;
    if (theaterActive) return;
    if (composerAttachments.length === 0) return;
    if (effectiveCompactChatState === 'input') return;
    requestCompactChatState('input');
  }, [composerAttachments.length, effectiveCompactChatState, isCompactSurface, requestCompactChatState, theaterActive]);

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
    if (!theaterActive && !catLocalTextOnly && !composerAttachments.length && openBrowserPairing(text)) {
      setDraft('');
      return;
    }
    submittingRef.current = true;
    let shouldRefocusCompactInput = false;
    try {
      let hostResult: unknown;
      if (theaterActive) {
        onTheaterSubmit?.(text);
      } else {
        // 发普通文字前先把排队/连发中的贴纸冲刷给后端，由后端按时间序并入本次打断轮
        if (compactToolbarStickersRef.current.pendingCount > 0) {
          compactToolbarStickersRef.current.flushPending({ force: true });
        }
        hostResult = onComposerSubmit?.({ text, submitMethod });
      }
      if (theaterActive) {
        setTheaterDraft('');
      } else if (catLocalTextOnly) {
        setCatDraft('');
      } else {
        setDraft('');
      }
      restoreCompactExportHistoryToBottomForOutgoingMessage();
      noteCompactSubmit({ stamp: true, hostResult, watch: text === '/neko watch' });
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

  // ── 防误触（见 compactPointerGuard.ts）─────────────────────────────────
  const compactSpeechRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const inRect = (element: Element | null | undefined, x: number, y: number) => {
      if (!element) return false;
      const rect = element.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0
        && x >= rect.left - 6 && x <= rect.right + 6 && y >= rect.top - 6 && y <= rect.bottom + 6;
    };
    const guard = createCompactPointerGuard({
      isInScope: ({ x, y }) => [
        compactFrameRef.current,
        compactChoiceLayerRef.current,
        compactSpeechRef.current,
        // 一次性的按钮点完那一串就收了：同一个地方紧跟着的第二下不能落到她身上
        document.querySelector('.compact-input-tool-drawer'),
        document.querySelector('.compact-tool-pop'),
        document.querySelector('.compact-export-history-anchor'),
        document.querySelector('.compact-history-visibility-handle'),
      ].some(element => inRect(element, x, y)),
      isSoftScopeTarget: target => target instanceof Node && (
        !!compactInputShellRef.current?.contains(target)
        || !!compactChoiceLayerRef.current?.contains(target)
        || (target instanceof Element && !!target.closest('.compact-export-history-anchor, .compact-history-visibility-handle'))
      ),
      onGuardChange: setCompactPointerGuarded,
    });
    compactPointerGuardRef.current = guard;
    return () => {
      guard.dispose();
      if (compactPointerGuardRef.current === guard) compactPointerGuardRef.current = null;
      setCompactPointerGuarded(false);
    };
  }, [isCompactSurface]);
  const guardCompactPointerHard = useCallback((only?: (point: { x: number; y: number }) => boolean) => {
    compactPointerGuardRef.current?.guardHard(only);
  }, []);
  const guardCompactPointerSoft = useCallback(() => {
    compactPointerGuardRef.current?.guardSoft();
  }, []);

  // 选项冒出来：鼠标底下可能换成了选项。和选项按钮自己的可点条件一致：加载占位、加载中的旧选项、
  // 输入框禁用时（比如在录音）都是灰的，变成能点的那一刻也算冒出来
  const compactChoicesClickable = compactChoiceLayerOpen
    && !composerDisabled
    && (choicePromptHasOptions || (visibleGalgameStyleOptions.length > 0 && !visibleGalgameStyleLoading));
  const previousCompactChoicesClickableRef = useRef(compactChoicesClickable);
  useEffect(() => {
    const wasClickable = previousCompactChoicesClickableRef.current;
    previousCompactChoicesClickableRef.current = compactChoicesClickable;
    if (wasClickable || !compactChoicesClickable) return undefined;
    // 选项层的位置下一帧才摆好（见上面的 updatePlacement），之后还要从条边上依次浮出来：
    // 只在某一帧看一次的话，它那时可能还没浮到鼠标底下。浮出来的这一段里每帧看一次，真落到鼠标底下才挡上
    // （鼠标停在条上别处、选项没碰到它时不挡，照常能点输入框和圆钮）
    const startedAt = performance.now();
    const watchMs = readCompactMotionMs('--nk-t-slow', 560) + 240;
    // 选项层里能点的东西都算：选项模式、破冰的选项按钮，小游戏邀请的接受 / 拒绝按钮
    const underChoices = ({ x, y }: { x: number; y: number }) => {
      const options = compactChoiceLayerRef.current?.querySelectorAll('button');
      return !!options && Array.from(options).some((option) => {
        const rect = option.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0
          && x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom;
      });
    };
    let frame = 0;
    const check = () => {
      frame = 0;
      guardCompactPointerHard(underChoices);
      if (compactPointerGuardRef.current?.isGuarded()) return;
      if (performance.now() - startedAt > watchMs) return;
      frame = window.requestAnimationFrame(check);
    };
    frame = window.requestAnimationFrame(() => {
      frame = window.requestAnimationFrame(check);
    });
    return () => {
      if (frame) window.cancelAnimationFrame(frame);
    };
  }, [compactChoicesClickable, guardCompactPointerHard]);

  // 最后一张图删掉：附件那一行收起，鼠标底下换了东西
  const previousCompactAttachmentPresenceRef = useRef(composerAttachments.length > 0);
  useEffect(() => {
    const had = previousCompactAttachmentPresenceRef.current;
    previousCompactAttachmentPresenceRef.current = composerAttachments.length > 0;
    if (had && composerAttachments.length === 0) guardCompactPointerHard();
  }, [composerAttachments.length, guardCompactPointerHard]);

  // 键盘走过来（Tab）才画清楚的焦点框；鼠标点进去不画
  const [compactKeyboardModality, setCompactKeyboardModality] = useState(false);
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Tab') setCompactKeyboardModality(true);
    };
    const handlePointerDown = () => setCompactKeyboardModality(false);
    document.addEventListener('keydown', handleKeyDown, true);
    document.addEventListener('pointerdown', handlePointerDown, true);
    return () => {
      document.removeEventListener('keydown', handleKeyDown, true);
      document.removeEventListener('pointerdown', handlePointerDown, true);
    };
  }, [isCompactSurface]);
  const [compactInputFocused, setCompactInputFocused] = useState(false);
  const [compactFocusWithin, setCompactFocusWithin] = useState(false);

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

  // ── 发送：肉垫抬起来再踩下去（样式库的踩爪印变量），踩完圆钮才退回加号 ──
  const [compactSendSettled, setCompactSendSettled] = useState(false);
  const compactSendPointerLockUntilRef = useRef(0);
  const startCompactSendStamp = useCallback(() => {
    const pawMs = readCompactMotionMs('--nk-t-paw', 480);
    if (pawMs <= 0) return;
    if (compactSendStampTimerRef.current !== null) window.clearTimeout(compactSendStampTimerRef.current);
    setCompactSendSettled(false);
    setCompactSendStamping(true);
    setCompactSendStampSeq(seq => seq + 1);
    const totalMs = Math.max(pawMs * 1.5, (pawMs * 1.2) + readCompactMotionMs('--nk-t-paw-press', 260)) + 40;
    compactSendPointerLockUntilRef.current = Date.now() + totalMs;
    compactSendStampTimerRef.current = window.setTimeout(() => {
      compactSendStampTimerRef.current = null;
      setCompactSendStamping(false);
      setCompactSendSettled(true);
    }, totalMs);
  }, []);
  useEffect(() => () => {
    if (compactSendStampTimerRef.current !== null) window.clearTimeout(compactSendStampTimerRef.current);
  }, []);

  // ── 发出去以后：你的字往上淡出，她这一行直接出三个点（她上一句不回来），然后她的回复逐字出现 ──
  // （等她回复的状态 compactAwaitingReply 在前面、回复尾巴那里就要用）
  const [compactAfterSend, setCompactAfterSend] = useState(false);
  const compactAfterSendTimerRef = useRef<number | null>(null);
  // awaitReply: false 的（比如小游戏邀请的接受、拒绝）不是发出一句话：只挡误触，不出三个点等她回
  const noteCompactSubmit = useCallback((options?: { stamp?: boolean; awaitReply?: boolean; hostResult?: unknown; watch?: boolean }) => {
    if (!isCompactSurface) return;
    guardCompactPointerHard();
    if (options?.stamp) startCompactSendStamp();
    if (options?.awaitReply === false) return;
    if (theaterActive || catLocalTextOnly || composerHidden) return;
    // 宿主说没发出去（图片处理失败、会话没起来等）就不等她回；宿主异步才知道结果的，先亮三个点，结果是没发出去再收掉这一次的
    const hostResult = options?.hostResult;
    if (hostResult === false) return;
    compactAwaitingReplySeqRef.current += 1;
    const awaiting = {
      id: compactAwaitingReplySeqRef.current,
      baselineTurn: getCompactPreviewTurnKey(compactMessagePreview),
      since: Date.now(),
      watch: options?.watch,
    };
    setCompactAwaitingReply(awaiting);
    if (hostResult && typeof (hostResult as PromiseLike<unknown>).then === 'function') {
      // 已经等到超时（标了「已停」）也认：同一次发送没发出去，旧话回来；更新的发送不动
      const dropIfStillThisSend = () => setCompactAwaitingReply(current => (current?.id === awaiting.id ? null : current));
      (hostResult as PromiseLike<unknown>).then(sent => {
        if (sent === false) dropIfStillThisSend();
      }, dropIfStillThisSend);
    }
    setCompactAfterSend(true);
    if (compactAfterSendTimerRef.current !== null) window.clearTimeout(compactAfterSendTimerRef.current);
    compactAfterSendTimerRef.current = window.setTimeout(() => {
      compactAfterSendTimerRef.current = null;
      setCompactAfterSend(false);
    }, Math.round(readCompactMotionMs('--nk-t-base', 360) * 0.75));
  }, [
    catLocalTextOnly,
    compactMessagePreview?.turnStartId,
    composerHidden,
    guardCompactPointerHard,
    isCompactSurface,
    startCompactSendStamp,
    theaterActive,
  ]);
  useEffect(() => () => {
    if (compactAfterSendTimerRef.current !== null) window.clearTimeout(compactAfterSendTimerRef.current);
  }, []);
  // 她开口了（新的一轮有字了）就不再是三个点；已经停了的等待，换了新的一轮就不用再藏旧话
  useEffect(() => {
    if (!compactAwaitingReply || !compactMessagePreview) return;
    if (getCompactPreviewTurnKey(compactMessagePreview) === compactAwaitingReply.baselineTurn) return;
    if (!compactAwaitingReply.settled) {
      if (!compactPreviewDisplayText) return;
      if (!compactMessagePreview.isStreaming && !compactMessagePreview.isRichCompanion) return;
    }
    setCompactAwaitingReply(null);
  }, [
    compactAwaitingReply,
    compactMessagePreview,
    compactPreviewDisplayText,
  ]);
  // 这一轮她没出声就结束了（或者一直不回）：三个点收掉，旧话不回来
  const settleCompactAwaitingReply = (current: typeof compactAwaitingReply) => (
    current && !current.settled ? { ...current, settled: true } : current
  );
  useEffect(() => {
    if (!compactAssistantStreamingGap?.turnEnded) return;
    const endedTurn = compactAssistantStreamingGap.turnId;
    // 结束的是发送前那一轮（她还没说完你就发了）：还在等新的一轮，三个点不收
    setCompactAwaitingReply(current => (
      current && current.baselineTurn && current.baselineTurn === endedTurn ? current : settleCompactAwaitingReply(current)
    ));
  }, [compactAssistantStreamingGap]);
  useEffect(() => {
    if (!compactAwaitingReply || compactAwaitingReply.settled) return undefined;
    const timer = window.setTimeout(() => setCompactAwaitingReply(settleCompactAwaitingReply), COMPACT_AWAITING_REPLY_MAX_MS);
    return () => window.clearTimeout(timer);
  }, [compactAwaitingReply]);
  useEffect(() => {
    if (theaterActive || catLocalTextOnly || composerHidden || !isCompactSurface) setCompactAwaitingReply(null);
  }, [catLocalTextOnly, composerHidden, isCompactSurface, theaterActive]);

  // ── 中间那一行：你在写显示你写的，没在写显示她说的 ──────────────────────
  const compactSpeechDots = !!compactAwaitingReply && !compactAwaitingReply.settled && !compactAfterSend;
  // 「她正在说」：三个点，或者这句的字还在流、还没按语音的节奏露完。
  // compactPreviewIsStreaming 是「留着她最后那句」的模式，说完以后也一直为真，单拿它当「正在说」的话，
  // 你打字时上沿那行小字永远不淡出。
  const compactSpeechRevealPending = compactPreviewIsStreaming
    && compactSpeechVisibleLength < compactPreviewText.length;
  const compactSpeechSpeaking = compactSpeechDots || (
    compactPreviewIsStreaming
    && !compactAwaitingReply
    && (!!compactMessagePreview?.isStreaming || compactSpeechRevealPending)
  );
  // 说完以后停 3 秒。「刚说完」要在说完的同一次渲染里就算上（渲染时比对上一次），
  // 放到 effect 里补的话中间会有一帧既不在说也不在停，上沿的小字当场就淡掉了
  const [compactSpeechLingering, setCompactSpeechLingering] = useState(false);
  const [compactSpeechWasSpeaking, setCompactSpeechWasSpeaking] = useState(compactSpeechSpeaking);
  if (compactSpeechWasSpeaking !== compactSpeechSpeaking) {
    setCompactSpeechWasSpeaking(compactSpeechSpeaking);
    setCompactSpeechLingering(!compactSpeechSpeaking);
  }
  useEffect(() => {
    if (!compactSpeechLingering) return undefined;
    const timer = window.setTimeout(() => setCompactSpeechLingering(false), COMPACT_SPEECH_TICKER_LINGER_MS);
    return () => window.clearTimeout(timer);
  }, [compactSpeechLingering]);
  const compactSpeechLive = compactSpeechSpeaking || compactSpeechLingering;
  const compactUserTyping = compactTextInputVisible && visibleDraft.length > 0;
  const compactSpeechShowsEmptyState = !compactSpeechDots && (compactSpeechHidesOldTurn
    ? !!compactEmptyStateText
    : (!!compactPreviewText
      && compactPreviewText === compactEmptyStateText
      && !compactMessagePreview?.text));
  const compactSpeechBlocked = composerHidden || audioMessageActive || compactTextEntryLocked;
  const [compactSpeechExpanded, setCompactSpeechExpanded] = useState(false);
  const [compactSpeechRows, setCompactSpeechRows] = useState(1);
  const [compactSpeechOverflowing, setCompactSpeechOverflowing] = useState(false);
  const [compactSpeechPosition, setCompactSpeechPosition] = useState<CompactSpeechPosition>('inline');
  const compactSpeechPositionRef = useRef<CompactSpeechPosition>('inline');
  useLayoutEffect(() => {
    if (!isCompactSurface) return;
    const step = getNextCompactSpeechPosition(compactSpeechPositionRef.current, {
      typing: compactUserTyping,
      live: compactSpeechLive,
      speaking: compactSpeechSpeaking,
      afterSend: compactAfterSend,
      expanded: compactSpeechExpanded,
    });
    if (step.snapFrom) {
      // 先不带过渡地摆到起点，再连续地移过去（例如上沿的小字已经淡掉时，她的话在条里原地淡入，不从上面飞回来）
      const node = compactSpeechRef.current;
      if (node) {
        node.setAttribute('data-speech-snap', 'true');
        node.setAttribute('data-speech-position', step.snapFrom);
        void node.offsetWidth;
        node.removeAttribute('data-speech-snap');
      }
    }
    if (step.position === compactSpeechPositionRef.current && !step.snapFrom) return;
    compactSpeechPositionRef.current = step.position;
    setCompactSpeechPosition(step.position);
  }, [compactAfterSend, compactSpeechExpanded, compactSpeechLive, compactSpeechSpeaking, compactUserTyping, isCompactSurface]);
  const compactSpeechTone = compactSpeechShowsEmptyState
    ? 'empty'
    : (compactInputFocused && !compactSpeechLive ? 'dim' : 'normal');
  // 逐字出来的时候（她在说，或者新手引导的台词）单行那一层显示句尾，新出来的字看得见；
  // 她说完（停的那 3 秒过去）以后回到句首，和体验页一样
  const compactSpeechView = !compactSpeechDots && (compactSpeechLive || !!compactMessagePreview?.isGuide)
    ? 'tail'
    : 'head';
  const compactSpeechExpandable = isCompactSurface
    && !compactSpeechBlocked
    && !compactSpeechDots
    && !compactSpeechShowsEmptyState
    // 正在整理按钮：这一行换成了整理的提示
    && !compactToolbarEditing
    && compactSpeechOverflowing
    && (
      (compactSpeechPosition === 'inline' && !compactUserTyping && !compactAfterSend)
      || compactSpeechPosition === 'ticker'
    );
  const compactSpeechShownRows = compactSpeechExpanded ? Math.min(COMPACT_SPEECH_MAX_ROWS, compactSpeechRows) : 1;

  // 量她的话：一行放不放得下（放不下才能展开看全文）、折行有几行、句尾要往左挪多少
  useLayoutEffect(() => {
    const node = compactSpeechRef.current;
    if (!isCompactSurface || !node) return;
    const wrap = node.querySelector<HTMLElement>('.compact-chat-speech-wrap');
    const line = node.querySelector<HTMLElement>('.compact-chat-capsule-text');
    const view = node.querySelector<HTMLElement>('.compact-chat-speech-view');
    if (!wrap || !line || !view) return;
    const wrapHeight = wrap.offsetHeight;
    const overflowing = wrapHeight > COMPACT_SURFACE_LINE_HEIGHT + 1;
    setCompactSpeechOverflowing(current => (current === overflowing ? current : overflowing));
    const rows = Math.max(1, Math.round(wrapHeight / COMPACT_SURFACE_LINE_HEIGHT));
    setCompactSpeechRows(current => (current === rows ? current : rows));
    if (compactSpeechExpanded) {
      view.style.setProperty('--compact-speech-fade-l', '0px');
      view.style.setProperty('--compact-speech-fade-r', '0px');
      // 展开着、她还在说：跟着往下长、滚到最新；多出 6 行在里面滚，上下沿渐隐
      const scroll = node.querySelector<HTMLElement>('.compact-chat-speech-scroll');
      if (scroll) {
        if (compactSpeechSpeaking) scroll.scrollTop = scroll.scrollHeight;
        const over = scroll.scrollHeight - scroll.clientHeight > 1;
        view.style.setProperty('--compact-speech-fade-t', over && scroll.scrollTop > 1 ? '10px' : '0px');
        view.style.setProperty('--compact-speech-fade-b', over && scroll.scrollTop + scroll.clientHeight < scroll.scrollHeight - 1 ? '10px' : '0px');
      }
      return;
    }
    view.style.setProperty('--compact-speech-fade-t', '0px');
    view.style.setProperty('--compact-speech-fade-b', '0px');
    const over = line.scrollWidth - view.clientWidth;
    if (over > 1) {
      const tail = compactSpeechView === 'tail';
      line.style.setProperty('--compact-speech-shift', tail ? `${-over}px` : '0px');
      view.style.setProperty('--compact-speech-fade-l', tail ? '22px' : '0px');
      view.style.setProperty('--compact-speech-fade-r', tail ? '0px' : '28px');
    } else {
      line.style.setProperty('--compact-speech-shift', '0px');
      view.style.setProperty('--compact-speech-fade-l', '0px');
      view.style.setProperty('--compact-speech-fade-r', '0px');
    }
  });

  const compactSpeechExpandedRef = useRef(false);
  const compactSpeechExpandableRef = useRef(false);
  const compactSpeechKeyboardExpandRef = useRef(false);
  // 「她还在说」也走 ref：展开回调只在真展开、收回的那一下才读它。放进回调的依赖里的话，她说完的那一刻回调换了身份，
  // 下面悬停监听的 effect 跟着重挂，会把还没到点的展开、收回计时器清掉（鼠标停着不动就再也不触发）
  const compactSpeechSpeakingRef = useRef(false);
  compactSpeechExpandedRef.current = compactSpeechExpanded;
  compactSpeechExpandableRef.current = compactSpeechExpandable;
  compactSpeechSpeakingRef.current = compactSpeechSpeaking;
  const setCompactSpeechExpandedState = useCallback((expanded: boolean, options?: { quiet?: boolean }) => {
    if (expanded === compactSpeechExpandedRef.current) return;
    if (expanded && !compactSpeechExpandableRef.current) return;
    // 收放途中（字藏着的那一段）不展开：点球那一下已经把全文收回了（见毛线球的 onClick），之后鼠标扫过她那一行
    // 也不再长高。收到头时桌面壳要量条的位置和大小，量到的得是条再放回来时的样子
    if (expanded && compactContentHiddenRef.current) return;
    compactSpeechExpandedRef.current = expanded;
    setCompactSpeechExpanded(expanded);
    const scroll = compactSpeechRef.current?.querySelector<HTMLElement>('.compact-chat-speech-scroll');
    if (scroll) {
      window.requestAnimationFrame(() => {
        // 她还在说：跟着最新一行；说完了（包括刚说完那 3 秒）：从开头看起
        scroll.scrollTop = expanded && compactSpeechSpeakingRef.current ? scroll.scrollHeight : 0;
      });
    }
    // 收回时玻璃变矮、上方的选项和历史往下落：鼠标底下可能换成别的东西（只拦换上来的新东西）
    if (!expanded && !options?.quiet) guardCompactPointerSoft();
  }, [guardCompactPointerSoft]);
  useEffect(() => {
    if (compactSpeechExpanded && !compactSpeechExpandable) setCompactSpeechExpandedState(false, { quiet: true });
  }, [compactSpeechExpandable, compactSpeechExpanded, setCompactSpeechExpandedState]);

  // 鼠标停在她那一行上约 0.25 秒展开，移开约 0.3 秒收回；停在历史把手上不算
  const compactSpeechZoneRef = useRef<(x: number, y: number) => boolean>(() => false);
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    let enterTimer = 0;
    let leaveTimer = 0;
    let lastPoint: { x: number; y: number } | null = null;
    const onHandle = (x: number, y: number) => {
      const handle = document.querySelector('.compact-history-visibility-handle');
      const rect = handle?.getBoundingClientRect();
      return !!rect && rect.width > 0 && x >= rect.left - 4 && x <= rect.right + 4 && y >= rect.top - 2 && y <= rect.bottom + 2;
    };
    const clearEnter = () => {
      if (enterTimer) window.clearTimeout(enterTimer);
      enterTimer = 0;
    };
    const clearLeave = () => {
      if (leaveTimer) window.clearTimeout(leaveTimer);
      leaveTimer = 0;
    };
    const handleMove = (event: PointerEvent) => {
      if (event.pointerType === 'touch') return;
      if (event.movementX === 0 && event.movementY === 0) return;
      if (compactPointerGuardRef.current?.isGuarded()) return;
      if (compactToolOriginDragRef.current?.moved || compactSurfaceResizeStateRef.current) return;
      lastPoint = { x: event.clientX, y: event.clientY };
      const inZone = compactSpeechZoneRef.current(event.clientX, event.clientY);
      if (inZone && onHandle(event.clientX, event.clientY) && !compactSpeechExpandedRef.current) {
        clearEnter();
        return;
      }
      if (inZone) {
        clearLeave();
        if (!compactSpeechExpandedRef.current && compactSpeechExpandableRef.current && !enterTimer) {
          enterTimer = window.setTimeout(() => {
            enterTimer = 0;
            if (!lastPoint) return;
            if (compactSpeechZoneRef.current(lastPoint.x, lastPoint.y) && !onHandle(lastPoint.x, lastPoint.y)) {
              setCompactSpeechExpandedState(true);
            }
          }, COMPACT_SPEECH_EXPAND_DELAY_MS);
        }
        return;
      }
      clearEnter();
      if (compactSpeechExpandedRef.current && !leaveTimer && !compactSpeechKeyboardExpandRef.current) {
        leaveTimer = window.setTimeout(() => {
          leaveTimer = 0;
          if (lastPoint && compactSpeechZoneRef.current(lastPoint.x, lastPoint.y)) return;
          setCompactSpeechExpandedState(false);
        }, COMPACT_SPEECH_COLLAPSE_DELAY_MS);
      }
    };
    // 触屏：长按展开，点别处收回
    let longPressTimer = 0;
    const handlePointerDown = (event: PointerEvent) => {
      if (event.pointerType !== 'touch') return;
      const point = { x: event.clientX, y: event.clientY };
      if (compactSpeechZoneRef.current(point.x, point.y)) {
        if (longPressTimer) window.clearTimeout(longPressTimer);
        longPressTimer = window.setTimeout(() => {
          longPressTimer = 0;
          setCompactSpeechExpandedState(true, { quiet: true });
        }, COMPACT_SPEECH_LONG_PRESS_MS);
        return;
      }
      if (compactSpeechExpandedRef.current) setCompactSpeechExpandedState(false, { quiet: true });
    };
    const cancelLongPress = () => {
      if (longPressTimer) window.clearTimeout(longPressTimer);
      longPressTimer = 0;
    };
    document.addEventListener('pointermove', handleMove, true);
    document.addEventListener('pointerdown', handlePointerDown, true);
    document.addEventListener('pointerup', cancelLongPress, true);
    document.addEventListener('pointercancel', cancelLongPress, true);
    return () => {
      clearEnter();
      clearLeave();
      cancelLongPress();
      document.removeEventListener('pointermove', handleMove, true);
      document.removeEventListener('pointerdown', handlePointerDown, true);
      document.removeEventListener('pointerup', cancelLongPress, true);
      document.removeEventListener('pointercancel', cancelLongPress, true);
    };
  }, [isCompactSurface, setCompactSpeechExpandedState]);

  // ── 几何：玻璃多高、往哪边长、文字区右缘让开几颗钮 ────────────────────
  const compactAttachmentsInGlass = isCompactSurface
    && !theaterActive
    && !catLocalTextOnly
    && !composerHidden
    && !audioMessageActive
    && composerAttachments.length > 0;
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
  const compactGeometry = getCompactSurfaceGeometry({
    inputRows: compactTextInputVisible ? compactInputRows : 1,
    speechExpandedRows: compactSpeechExpanded && compactSpeechPosition === 'inline' ? compactSpeechShownRows : 0,
    attachmentsVisible: compactAttachmentsInGlass,
    direction: compactGrowDirection,
  });
  const compactNarrow = compactSurfaceMeasuredWidth < 300;
  const compactHasPayloadForButtons = compactInputHasPayload || compactSendStamping;
  // 打了字：加号缩小挪到圆钮左边（太窄时不挪出来）
  const compactPlusOut = compactHasPayloadForButtons
    && !compactSpeechBlocked
    && !theaterActive
    && !catLocalTextOnly
    && compactSurfaceMeasuredWidth >= COMPACT_PLUS_OUT_MIN_WIDTH;
  // 小麦克风：点进去以后在圆钮左边；窄的时候打了字先藏它（加号优先）
  const compactMicShown = !!audioMessageControl
    && !composerHidden
    && (audioMessageActive || (
      (compactFocusWithin || visibleDraft.length > 0 || compactInputHasPayload)
      && !compactSpeechBlocked
      && !(compactNarrow && compactPlusOut)
    ));
  // 麦克风藏起来的时候（没聚焦、条窄在打字）也退出 Tab 顺序，免得 Tab 到一个看不见的按钮开始录音；
  // 录音中它一直在（停止、取消、发送都要够得着）
  useLayoutEffect(() => {
    if (!isCompactSurface) return;
    const composer = compactFrameRef.current?.querySelector(':scope > .audio-message-composer');
    if (!composer) return;
    if (compactMicShown && !compactCollapsing && !compactToolbarEditingShown) composer.removeAttribute('inert');
    else composer.setAttribute('inert', '');
  });
  // 收放中（字、把手藏着）：藏着的输入框和附件、圆钮、加号、拖边、她那一行也退出 Tab 顺序、不接点击
  // （不然 Tab 到看不见的圆钮按空格就把草稿发出去了）；球不在里面，照常能点来掉头。
  // 整理时文字那一行换成提示，藏起来的是打字框、「点进去打字」、小加号和她那一行：一样退出来（样式里那条规则的同一批）
  useLayoutEffect(() => {
    if (!isCompactSurface) return;
    const shell = compactInputShellRef.current;
    shell
      ?.querySelectorAll('.compact-chat-surface-clip, .compact-input-tool-toggle, .compact-chat-resize-handle')
      .forEach((element) => element.toggleAttribute('inert', compactCollapsing));
    shell
      ?.querySelectorAll('.compact-input-tool-plus, .compact-chat-speech')
      .forEach((element) => element.toggleAttribute('inert', compactCollapsing || compactToolbarEditingShown));
    shell
      ?.querySelectorAll('.composer-input, .compact-chat-capsule-button')
      .forEach((element) => element.toggleAttribute('inert', compactToolbarEditingShown));
  });
  const compactTextRightPad = compactPlusOut
    ? (compactMicShown ? 130 : 94)
    : (compactMicShown ? 94 : 58);
  const compactTickerLift = compactSpeechPosition === 'ticker'
    ? (compactSpeechShownRows * COMPACT_SURFACE_LINE_HEIGHT * 13 / 17) + 17
    : 0;
  const compactSurfaceGeometryStyle = {
    '--compact-frame-h': `${compactGeometry.frameHeight}px`,
    '--compact-down': `${compactGeometry.down}px`,
    '--compact-text-h': `${compactGeometry.textHeight}px`,
    '--compact-sec-h': `${compactGeometry.sectionHeight}px`,
    '--compact-att-h': `${compactGeometry.attachmentHeight}px`,
    '--compact-att-y': `${compactGeometry.attachmentOffset}px`,
    '--compact-text-pr': `${compactTextRightPad}px`,
    '--compact-speech-h': `${compactSpeechShownRows * COMPACT_SURFACE_LINE_HEIGHT}px`,
    '--compact-ticker-lift': `${compactTickerLift.toFixed(1)}px`,
  } as CSSProperties;
  // ── 挂着的按钮摆在哪（compactToolbarGeometry.ts）：坐标以文字那一行的底边为零 ──
  const compactGlassTop = -(compactGeometry.sectionHeight
    + (compactGrowDirection === 'up' ? compactGeometry.attachmentHeight : 0));
  const compactToolbarGlassEdge = compactGrowDirection === 'up' ? compactGlassTop : compactGeometry.attachmentHeight;
  // 往上挂、上沿外面又有她那行小字：让到小字上面
  const compactToolbarExtraGap = compactGrowDirection === 'up' && compactTickerLift > 0
    ? Math.round(compactTickerLift) - 22
    : 0;
  // 引导临时补上以后可能超过 12 个：多出来的收着，不往外挂
  const compactToolbarHungCount = Math.min(compactToolbarIds.length, COMPACT_TOOLBAR_MAX_ITEMS);
  compactToolbarCountRef.current = compactToolbarHungCount;
  const compactToolbarLayoutInsets = compactToolbarGuideActive && compactToolbarTooNarrowForGuide ? NO_TOOLBAR_INSETS : compactToolbarInsets;
  const compactToolbarLayout = useMemo(() => getCompactToolbarLayout({
    width: compactSurfaceMeasuredWidth,
    count: compactToolbarHungCount,
    direction: compactGrowDirection,
    glassEdge: compactToolbarGlassEdge,
    extraGap: compactToolbarExtraGap,
    insets: compactToolbarLayoutInsets,
    roomBelow: compactRoomBelow,
  }), [
    compactGrowDirection,
    compactRoomBelow,
    compactSurfaceMeasuredWidth,
    compactToolbarExtraGap,
    compactToolbarGlassEdge,
    compactToolbarHungCount,
    compactToolbarLayoutInsets,
  ]);
  const compactToolbarNextFootprint = compactDrawerShown
    ? `${compactGrowDirection}:${compactToolbarLayout.box.top}:${compactToolbarLayout.box.height}:${compactToolbarLayout.width}`
    : '';
  if (compactToolbarNextFootprint !== compactToolbarFootprint) setCompactToolbarFootprint(compactToolbarNextFootprint);
  // 往下挂着时，多出一排、加了附件，或者条被挪动、窗口变小：往下已经放不下就整块翻到上面；还放得下就不动
  useLayoutEffect(() => {
    if (!compactToolDrawerOpen || compactGrowDirection !== 'down') return undefined;
    const needed = getCompactToolbarDepth(compactToolbarLayout);
    const fitsBelow = () => {
      const room = Math.floor(measureCompactSpaceBelow());
      setCompactRoomBelow(room);
      return room >= needed;
    };
    if (!fitsBelow()) {
      setCompactGrowDirection('up');
      return undefined;
    }
    let frameId = 0;
    const scheduleRecheck = () => {
      if (frameId) return;
      frameId = window.requestAnimationFrame(() => {
        frameId = 0;
        if (!fitsBelow()) setCompactGrowDirection('up');
      });
    };
    const visualViewport = window.visualViewport;
    window.addEventListener('resize', scheduleRecheck);
    window.addEventListener('neko:compact-surface-layout-change', scheduleRecheck);
    window.addEventListener('neko:desktop-compact-layout-change', scheduleRecheck);
    visualViewport?.addEventListener('resize', scheduleRecheck);
    return () => {
      if (frameId) window.cancelAnimationFrame(frameId);
      window.removeEventListener('resize', scheduleRecheck);
      window.removeEventListener('neko:compact-surface-layout-change', scheduleRecheck);
      window.removeEventListener('neko:desktop-compact-layout-change', scheduleRecheck);
      visualViewport?.removeEventListener('resize', scheduleRecheck);
    };
  }, [compactGrowDirection, compactToolDrawerOpen, compactToolbarLayout, measureCompactSpaceBelow]);
  // 往上挂着或弹出向上浮层时，条上方的东西（历史、音乐条、串门条、推荐卡）整体顺滑上移避让
  const compactToolbarHangersReserve = compactDrawerShown && compactGrowDirection === 'up'
    ? Math.ceil(compactGlassTop - compactToolbarLayout.highest) + 12
    : 0;
  const compactToolbarReserve = compactDrawerShown
    ? Math.max(compactToolbarHangersReserve, compactPopoverReserve.above)
    : 0;
  // 往下挂着时它们吊在玻璃外面：条停得太靠上、那些东西到了条下方，要排在按钮下面
  const compactToolbarHangersBelowReserve = compactDrawerShown && compactGrowDirection === 'down'
    ? Math.ceil(compactToolbarLayout.box.height)
    : 0;
  const compactToolbarBelowReserve = compactDrawerShown
    ? Math.max(compactToolbarHangersBelowReserve, compactPopoverReserve.below)
    : 0;
  useEffect(() => {
    const root = document.documentElement;
    if (!isCompactSurface) {
      root.style.removeProperty('--compact-tool-hang-reserve');
      root.style.removeProperty('--compact-tool-hang-below-reserve');
      refreshCompactStackPlacement();
      return undefined;
    }
    root.style.setProperty('--compact-tool-hang-reserve', `${compactToolbarReserve}px`);
    root.style.setProperty('--compact-tool-hang-below-reserve', `${compactToolbarBelowReserve}px`);
    refreshCompactStackPlacement();
    return undefined;
  }, [compactToolbarBelowReserve, compactToolbarReserve, isCompactSurface, refreshCompactStackPlacement]);
  useEffect(() => () => {
    const root = document.documentElement;
    root.style.removeProperty('--compact-tool-hang-reserve');
    root.style.removeProperty('--compact-tool-hang-below-reserve');
  }, []);

  // 上方的东西（历史、音乐条、选项在上方时）要让开上沿的小字
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    document.documentElement.style.setProperty('--compact-speech-ticker-lift', `${compactTickerLift.toFixed(1)}px`);
    refreshCompactStackPlacement();
    return () => {
      document.documentElement.style.removeProperty('--compact-speech-ticker-lift');
      refreshCompactStackPlacement();
    };
  }, [compactTickerLift, isCompactSurface, refreshCompactStackPlacement]);

  // 她那一行的「区域」：条里那一行是整行高（文字区左缘到右边按钮之前），上沿小字是它那块小签
  compactSpeechZoneRef.current = (x: number, y: number) => {
    const node = compactSpeechRef.current;
    const frame = compactFrameRef.current;
    if (!node || !frame) return false;
    if (compactSpeechPositionRef.current === 'ticker') {
      const label = node.querySelector('.compact-chat-speech-label')?.getBoundingClientRect();
      return !!label && x >= label.left && x <= label.right && y >= label.top && y <= label.bottom;
    }
    if (compactSpeechPositionRef.current !== 'inline') return false;
    const frameRect = frame.getBoundingClientRect();
    const speechRect = node.getBoundingClientRect();
    const anchor = frameRect.bottom - compactGeometry.down;
    return x >= frameRect.left + 64 - 6
      && x <= frameRect.right - compactTextRightPad + 4
      && y >= Math.min(speechRect.top, anchor - 54) - 2
      && y <= anchor;
  };

  // 多行：打字框立刻换高度（底边钉住），里面的字从原来的位置连续挪过去，和玻璃长高用同一条曲线
  const previousCompactTextHeightRef = useRef(compactGeometry.textHeight);
  useLayoutEffect(() => {
    const previous = previousCompactTextHeightRef.current;
    previousCompactTextHeightRef.current = compactGeometry.textHeight;
    const input = compactInputRef.current;
    if (!input || previous === compactGeometry.textHeight || !input.value) return;
    if (typeof input.animate !== 'function') return;
    const duration = readCompactMotionMs('--nk-t-base', 360);
    if (duration <= 0) return;
    const delta = compactGeometry.textHeight - previous;
    let from = delta;
    const running = input.getAnimations?.().find(animation => animation.id === 'compact-input-rows');
    if (running) {
      const translate = window.getComputedStyle(input).translate || '';
      from = delta + (Number.parseFloat(translate.split(' ')[1] || '0') || 0);
      running.cancel();
    }
    const easing = window.getComputedStyle(document.documentElement).getPropertyValue('--nk-ease').trim() || 'ease';
    const animation = input.animate([{ translate: `0 ${from}px` }, { translate: '0 0' }], { duration, easing });
    animation.id = 'compact-input-rows';
  }, [compactGeometry.textHeight]);

  // 打字框滚动时上下沿渐隐
  const updateCompactInputScrollMask = useCallback(() => {
    const input = compactInputRef.current;
    if (!input) return;
    const over = input.scrollHeight - input.clientHeight > 1;
    input.toggleAttribute('data-scroll-top', over && input.scrollTop > 1);
    input.toggleAttribute('data-scroll-bottom', over && input.scrollTop + input.clientHeight < input.scrollHeight - 1);
  }, []);
  // 字变了、行数变了（打字框换了高度）：光标在末尾的话跟到最底（见 pinCompactInputToEnd）
  useLayoutEffect(() => {
    const input = compactInputRef.current;
    if (input && compactTextInputVisible) pinCompactInputToEnd(input);
    updateCompactInputScrollMask();
  }, [compactInputRows, compactTextInputVisible, updateCompactInputScrollMask, visibleDraft]);

  // ── 挂着的那些按钮各是什么 ─────────────────────────────────────────────
  // 一次性的点完收回（鼠标底下换成了附件或文字区：动过之前不收第二下）；开关型的、道具不收
  const runCompactTool = (toolId: string, action: (() => void) | undefined) => () => {
    const inputWasFocused = document.activeElement === compactInputRef.current;
    action?.();
    if (!COMPACT_ONE_SHOT_TOOLS.has(toolId)) return;
    closeCompactToolDrawer();
    guardCompactPointerHard();
    if (inputWasFocused || toolId === 'import' || toolId === 'screenshot') {
      window.requestAnimationFrame(() => {
        const input = compactInputRef.current;
        if (input && !input.disabled) input.focus({ preventScroll: true });
      });
    }
  };
  const openCompactPluginPanel = useCallback((pluginId: string) => {
    compactPluginIntentSeqRef.current += 1;
    const ref = { page: 'plugin' as const, plugin: pluginId };
    if (onOpenPowerDetail) {
      onOpenPowerDetail(ref);
    } else {
      const hud = (window as unknown as {
        AgentHUD?: { openPowerWindow?: (detailRef: typeof ref) => void };
      }).AgentHUD;
      hud?.openPowerWindow?.(ref);
    }
    setCompactToolPopoverId(null);
  }, [onOpenPowerDetail]);

  const openCompactPluginPopover = useCallback((
    pluginId: string,
    view: CompactPluginPopoverView,
    fromKeyboard: boolean,
  ) => {
    compactPluginIntentSeqRef.current += 1;
    const itemId = makeCompactPluginItemId(pluginId);
    setCompactToolbarEditing(false);
    setCompactToolPopoverFromKeyboard(fromKeyboard);
    setCompactPluginPopoverView(view);
    setCompactToolPopoverId(itemId);
  }, []);

  // A character change also invalidates popovers and hints still waiting for an older plugin action.
  useLayoutEffect(() => {
    compactPluginIntentSeqRef.current += 1;
  }, [assistantName]);

  const handleCompactPluginRunAction = useCallback(async (
    pluginId: string,
    entryId: string,
    options?: { openPopoverOnActionableError?: boolean },
  ) => {
    const intentSeq = options?.openPopoverOnActionableError
      ? ++compactPluginIntentSeqRef.current
      : compactPluginIntentSeqRef.current;
    const { result, feedback } = await compactToolbarPlugins.runQuickAction(pluginId, entryId);
    if (compactPluginIntentSeqRef.current !== intentSeq) return;
    if (!result.ok && options?.openPopoverOnActionableError) {
      if (
        result.errorCode === 'nekopower_disabled'
        || result.errorCode === 'plugin_not_running'
        || result.errorCode === 'plugin_needs_attention'
      ) {
        if (compactPluginIntentSeqRef.current === intentSeq) {
          openCompactPluginPopover(pluginId, 'quick', false);
          return;
        }
      }
    }
    if (options?.openPopoverOnActionableError) {
      pushCompactExternalHint(feedback.message, !result.ok);
    }
  }, [compactToolbarPlugins, openCompactPluginPopover, pushCompactExternalHint]);

  const handleCompactPluginToggle = useCallback(async (
    pluginId: string,
    nextEnabled: boolean,
    options?: { openPopoverOnActionableError?: boolean; pluginName?: string },
  ) => {
    const intentSeq = options?.openPopoverOnActionableError
      ? ++compactPluginIntentSeqRef.current
      : compactPluginIntentSeqRef.current;
    const { result, feedback } = await compactToolbarPlugins.togglePlugin(pluginId, nextEnabled);
    if (compactPluginIntentSeqRef.current !== intentSeq) return;
    if (!result.ok && options?.openPopoverOnActionableError) {
      if (
        result.errorCode === 'nekopower_disabled'
        || result.errorCode === 'plugin_needs_attention'
      ) {
        if (compactPluginIntentSeqRef.current === intentSeq) {
          openCompactPluginPopover(pluginId, 'quick', false);
          return;
        }
      }
    }
    if (options?.openPopoverOnActionableError) {
      const name = options.pluginName || pluginId;
      const text = result.ok
        ? (result.enabled
          ? i18n('chat.toolbarPluginStartedNamed', '{{name}} started', { name })
          : i18n('chat.toolbarPluginStoppedNamed', '{{name}} stopped', { name }))
        : feedback.message;
      pushCompactExternalHint(text, !result.ok);
    }
  }, [compactToolbarPlugins, openCompactPluginPopover, pushCompactExternalHint]);

  const compactToolbarEntryList: CompactToolbarEntry[] = [
    {
      id: 'screenshot',
      icon: 'screenshot',
      label: i18n('chat.toolDrawerScreenshot', 'Screenshot'),
      ariaLabel: resolvedScreenshotAriaLabel,
      isProp: false,
      disabled: composerDisabled,
      onActivate: runCompactTool('screenshot', onComposerScreenshot),
    },
    {
      id: 'import',
      icon: 'image-add',
      label: i18n('chat.toolDrawerImport', 'Image'),
      ariaLabel: resolvedImportImageAriaLabel,
      isProp: false,
      disabled: composerDisabled,
      onActivate: runCompactTool('import', onComposerImportImage),
    },
    {
      id: 'jukebox',
      icon: 'music',
      label: i18n('chat.toolDrawerJukebox', 'Music'),
      ariaLabel: jukeboxButtonAriaLabel,
      isProp: false,
      disabled: composerDisabled,
      onActivate: runCompactTool('jukebox', onJukeboxClick),
    },
    {
      id: 'galgame',
      icon: 'choices',
      label: i18n('chat.toolDrawerChoices', 'Ideas'),
      ariaLabel: resolvedGalgameAriaLabel,
      isProp: false,
      pressed: galgameModeEnabled,
      disabled: composerDisabled,
      extraClassName: 'composer-galgame-btn',
      onActivate: runCompactTool('galgame', onGalgameModeToggle),
    },
    {
      id: 'translate',
      icon: 'translate',
      label: i18n('chat.toolDrawerTranslate', 'Translate'),
      ariaLabel: resolvedTranslateAriaLabel,
      isProp: false,
      pressed: translateEnabled,
      disabled: composerDisabled,
      extraClassName: 'composer-translate-btn',
      onActivate: runCompactTool('translate', onTranslateToggle),
    },
    {
      id: 'export',
      icon: 'export',
      label: i18n('chat.toolDrawerExport', 'Export'),
      ariaLabel: compactExportControlsButtonLabel,
      isProp: false,
      pressed: compactExportControlsVisible,
      disabled: composerDisabled,
      onActivate: runCompactTool('export', handleCompactExportControlsToggle),
    },
    {
      id: 'play',
      icon: 'play',
      label: i18n('chat.toolDrawerPlay', 'Play together'),
      ariaLabel: i18n('chat.toolDrawerPlay', 'Play together'),
      isProp: false,
      hasPopup: true,
      disabled: composerDisabled || compactToolbarGuideActive,
      onActivate: (event) => {
        if (composerDisabled || compactToolbarGuideActive) return;
        compactPluginIntentSeqRef.current += 1;
        setCompactToolbarEditing(false);
        setCompactToolPopoverFromKeyboard(event.detail === 0);
        setCompactToolPopoverId(current => (current === 'play' ? null : 'play'));
      },
    },
    {
      id: 'watch',
      icon: 'watch',
      label: i18n('chat.toolDrawerWatch', 'Watch together'),
      ariaLabel: i18n('chat.toolDrawerWatch', 'Watch together'),
      isProp: false,
      hasPopup: true,
      disabled: composerDisabled || compactToolbarGuideActive,
      onActivate: (event) => {
        if (composerDisabled || compactToolbarGuideActive) return;
        compactPluginIntentSeqRef.current += 1;
        setCompactToolbarEditing(false);
        setCompactToolPopoverFromKeyboard(event.detail === 0);
        setCompactToolPopoverId(current => (current === 'watch' ? null : 'watch'));
      },
    },
    {
      id: 'sticker',
      icon: 'sticker',
      label: i18n('chat.toolDrawerSticker', 'Stickers'),
      ariaLabel: i18n('chat.toolDrawerSticker', 'Stickers'),
      isProp: false,
      hasPopup: true,
      disabled: composerDisabled || compactToolbarGuideActive,
      onActivate: (event) => {
        if (composerDisabled || compactToolbarGuideActive) return;
        compactPluginIntentSeqRef.current += 1;
        setCompactToolbarEditing(false);
        setCompactToolPopoverFromKeyboard(event.detail === 0);
        setCompactStickerEditId(null);
        setCompactStickerPopoverView('grid');
        setCompactToolPopoverId(current => (current === 'sticker' ? null : 'sticker'));
      },
    },
    ...toolIconItems.map((item): CompactToolbarEntry => {
      const label = getToolItemLabel(item);
      const icon = COMPACT_PROP_ICONS[item.id];
      return {
        id: item.id,
        ...(icon ? { icon } : { imageUrl: withAvatarToolAssetVersion(item.iconImagePath) }),
        label,
        ariaLabel: label,
        isProp: true,
        pressed: activeAvatarToolId === item.id,
        disabled: composerDisabled,
        // 点一下拿起、再点放下；拿着一样时点另一样就是换
        onActivate: event => selectAvatarTool(item, event),
      };
    }),
    ...compactToolbarPlugins.plugins.map((plugin): CompactToolbarEntry => {
      const itemId = makeCompactPluginItemId(plugin.id);
      const override = compactToolbarPlugins.overrides[plugin.id];
      const resolved = resolveToolbarPluginAction(plugin, override);
      const running = isPluginRunningStatus(plugin.status);
      const attention = isPluginAttentionStatus(plugin.status);
      const busy = compactToolbarPlugins.busyPlugins.has(plugin.id)
        || plugin.quick_actions.some(qa => compactToolbarPlugins.busyEntries.has(`${plugin.id}:${qa.id}`));
      return {
        id: itemId,
        customArt: <CompactPluginMotif pluginId={plugin.id} motifId={plugin.toolbar?.motif} />,
        label: plugin.name,
        ariaLabel: plugin.name,
        isProp: false,
        isPlugin: true,
        pressed: resolved.kind === 'toggle' ? running : undefined,
        hasPopup: resolved.kind === 'quick_actions',
        busy,
        attention,
        searchText: `${plugin.id} ${plugin.short_description} ${plugin.description}`,
        disabled: composerDisabled || compactToolbarGuideActive,
        onActivate: (event) => {
          if (composerDisabled || compactToolbarGuideActive) return;
          if (resolved.kind === 'quick_actions') {
            compactPluginIntentSeqRef.current += 1;
            setCompactToolbarEditing(false);
            setCompactToolPopoverFromKeyboard(event.detail === 0);
            if (compactToolPopoverId === itemId && compactPluginPopoverView === 'quick') {
              setCompactToolPopoverId(null);
            } else {
              setCompactPluginPopoverView('quick');
              setCompactToolPopoverId(itemId);
            }
            return;
          }
          if (resolved.kind === 'panel') {
            openCompactPluginPanel(plugin.id);
            return;
          }
          if (resolved.kind === 'entry') {
            setCompactToolPopoverId(null);
            void handleCompactPluginRunAction(plugin.id, resolved.entry.id, {
              openPopoverOnActionableError: true,
            });
            return;
          }
          // toggle
          setCompactToolPopoverId(null);
          void handleCompactPluginToggle(plugin.id, !running, {
            openPopoverOnActionableError: true,
            pluginName: plugin.name,
          });
        },
        onContextMenu: (event) => {
          if (composerDisabled || compactToolbarGuideActive) return;
          event.preventDefault();
          openCompactPluginPopover(plugin.id, 'mode', false);
        },
        onConfigureMode: (fromKeyboard) => {
          if (composerDisabled || compactToolbarGuideActive) return;
          openCompactPluginPopover(plugin.id, 'mode', fromKeyboard);
        },
      };
    }),
  ];
  const compactToolbarEntries = new Map(compactToolbarEntryList.map(entry => [entry.id, entry]));
  const handleCompactToolbarChange = (nextIds: CompactToolbarItemId[]) => {
    // 拿掉的是开着的开关：顺手关上，不然没有地方能关它
    compactToolbarIds.forEach((id) => {
      if (nextIds.includes(id)) return;
      if (id === 'translate' && translateEnabled) onTranslateToggle?.();
      if (id === 'galgame' && galgameModeEnabled) onGalgameModeToggle?.();
      if (id === compactToolPopoverId) setCompactToolPopoverId(null);
    });
    changeCompactToolbar(nextIds);
  };
  const handleCompactToolbarEditingChange = (nextEditing: boolean) => {
    if (nextEditing) {
      compactPluginIntentSeqRef.current += 1;
      setCompactToolPopoverId(null);
    }
    setCompactToolbarEditing(nextEditing);
    if (!nextEditing) return;
    // 整理时文字那一行换成提示：手上的道具放下，光标离开打字框，展开着的她的全文收回
    clearActiveAvatarToolSelection({ insideHostWindow: true });
    setCompactSpeechExpandedState(false, { quiet: true });
    if (document.activeElement === compactInputRef.current) compactInputRef.current?.blur();
  };
  // 有开关型的工具开着（或者手上拿着道具）、那一串收着：加号角上一个小圆点
  const compactToolHeldIndicator = !compactDrawerShown && (translateEnabled || galgameModeEnabled || !!activeToolItem);
  // ── 右边圆钮：同一颗钮在加号、叉（按钮挂着，整颗亮起）、肉垫（能发送，整颗点亮）之间变 ──
  const compactToolToggleActsAsSubmit = effectiveCompactChatState === 'input' && compactInputHasPayload;
  const compactToolToggleVisible = isCompactSurface
    && !composerHidden
    && (!theaterActive || compactToolToggleActsAsSubmit || compactSendStamping)
    && (!catLocalTextOnly || compactToolToggleActsAsSubmit || compactSendStamping);
  const compactToolToggleFace: 'plus' | 'close' | 'send' = compactTextEntryLocked && !compactToolToggleActsAsSubmit
    ? 'plus'
    : compactSendStamping || compactToolToggleActsAsSubmit
      ? 'send'
      : compactDrawerShown
        ? 'close'
        : 'plus';
  // 踩完以后还停在肉垫（又打了字）：不再重播点亮那一下
  useEffect(() => {
    if (compactToolToggleFace !== 'send') setCompactSendSettled(false);
  }, [compactToolToggleFace]);
  const compactToolDrawerCloseLabel = i18n('chat.toolDrawerClose', 'Hide tools');
  const compactToolToggleLabel = compactToolToggleFace === 'send'
    ? sendButtonLabel
    : compactToolToggleFace === 'close'
      ? compactToolDrawerCloseLabel
      : overflowMenuAriaLabel;
  const compactToolToggleSubmits = compactToolToggleFace === 'send' && !compactSendStamping;
  // 键盘打开：Enter / 空格按在开关上，接着来的那一下 click 才算。不能只看 click 的 detail 为 0——
  // 新手引导用脚本 .click() 打开，那一下的 detail 也是 0，焦点不该被挪走
  const noteCompactToggleKey = (event: { key: string }) => {
    compactToggleKeyActivationRef.current = event.key === 'Enter' || event.key === ' ';
  };
  const releaseCompactToggleKey = () => {
    // 空格是抬起时才 click：等这一下 click 过去再清
    window.setTimeout(() => { compactToggleKeyActivationRef.current = false; }, 0);
  };
  const takeCompactToggleKeyActivation = (event: { detail: number }) => {
    const keyboard = compactToggleKeyActivationRef.current && event.detail === 0;
    compactToggleKeyActivationRef.current = false;
    return keyboard;
  };
  const compactInputToolToggleButton = compactToolToggleVisible ? (
    <button
      key="compact-input-tool-toggle"
      className={`send-button-circle compact-input-tool-toggle${compactDrawerShown ? ' is-open' : ''}${
        compactSendStamping ? ' is-stamping' : ''}${compactSendSettled ? ' is-settled' : ''}`}
      ref={compactInputToolToggleRef}
      // 发送那一下肉垫还在踩的时候不再接一次发送
      type={compactToolToggleSubmits ? 'submit' : 'button'}
      data-face={compactToolToggleFace}
      data-stamp-seq={compactSendStamping ? compactSendStampSeq : undefined}
      data-compact-no-drag="true"
      data-compact-hit-region="true"
      data-compact-hit-region-id="input:tool-toggle"
      data-compact-hit-region-kind="input-tool-toggle"
      aria-label={compactToolToggleLabel}
      aria-expanded={compactToolToggleFace === 'send' ? undefined : compactDrawerShown}
      aria-controls={compactToolToggleFace === 'send' ? undefined : 'compact-input-tool-drawer'}
      // 发送：悬停提示里写「回车发送，Shift+回车换行」（这句不再占着中间那一行）
      data-neko-tooltip={compactToolToggleFace === 'send' ? inputPlaceholder : compactToolToggleLabel}
      data-neko-tooltip-placement="top"
      disabled={compactToolToggleFace === 'send' ? !canSubmit && !compactSendStamping : composerDisabled}
      onPointerDown={compactToolToggleSubmits ? undefined : beginCompactToolOriginDrag}
      onPointerMove={compactToolToggleSubmits ? undefined : updateCompactToolOriginDrag}
      onPointerUp={compactToolToggleSubmits ? undefined : endCompactToolOriginDrag}
      onPointerCancel={compactToolToggleSubmits ? undefined : endCompactToolOriginDrag}
      onMouseDown={(event) => {
        // 用鼠标点圆钮不拿焦点：不把光标从打字框里抢走，没点进去时也不因为焦点落在圆钮上就冒出小麦克风
        event.preventDefault();
      }}
      onBlur={scheduleCompactInputCollapse}
      onKeyDown={noteCompactToggleKey}
      onKeyUp={releaseCompactToggleKey}
      onClick={compactToolToggleSubmits ? (event) => {
        // A real pointer click is explicit user intent to send, even if an IME
        // composition is still active. Implicit keyboard submits have detail=0.
        composerExplicitPointerSubmitRef.current = event.detail > 0;
        if (event.detail > 0 && Date.now() < compactSendPointerLockUntilRef.current) {
          event.preventDefault();
        }
      } : (event) => {
        // 拖动聊天条后补发的 click 已在 origin-drag 里置位抑制，这里消费掉，避免误开关。
        if (compactToolOriginSuppressClickRef.current) {
          compactToolOriginSuppressClickRef.current = false;
          return;
        }
        if (compactSendStamping) {
          event.preventDefault();
          return;
        }
        toggleCompactToolDrawer({ keyboard: takeCompactToggleKeyActivation(event) });
      }}
    >
      <span className="compact-orb-disc" aria-hidden="true">
        <span className="compact-orb-face" />
        <span className="compact-orb-litbox"><span className="compact-orb-lit" /></span>
        <span className="compact-orb-glow" />
        <span className="compact-orb-icons"><span className="compact-orb-paw" /></span>
      </span>
      <span className="compact-orb-star" aria-hidden="true" />
    </button>
  ) : null;
  // 加号是同一个记号：平时坐在圆钮正中（不接鼠标，圆钮接），圆钮放出来时转 45° 成叉；
  // 打了字以后连续地缩小、挪到圆钮左边成为一颗小钮，点它一样开关。
  const compactInputToolPlusButton = compactToolToggleVisible && !catLocalTextOnly && !theaterActive ? (
    <button
      key="compact-input-tool-plus"
      className="compact-input-tool-plus"
      type="button"
      data-out={compactPlusOut ? 'true' : undefined}
      data-open={compactDrawerShown ? 'true' : undefined}
      data-held={compactToolHeldIndicator ? 'true' : undefined}
      data-compact-no-drag="true"
      data-compact-hit-region={compactPlusOut ? 'true' : undefined}
      data-compact-hit-region-id="input:tool-plus"
      data-compact-hit-region-kind="input-tool-toggle"
      aria-hidden={compactPlusOut ? undefined : 'true'}
      aria-label={compactDrawerShown ? compactToolDrawerCloseLabel : overflowMenuAriaLabel}
      aria-expanded={compactPlusOut ? compactDrawerShown : undefined}
      aria-controls={compactPlusOut ? 'compact-input-tool-drawer' : undefined}
      data-neko-tooltip={compactPlusOut ? (compactDrawerShown ? compactToolDrawerCloseLabel : overflowMenuAriaLabel) : undefined}
      data-neko-tooltip-placement="top"
      tabIndex={compactPlusOut ? 0 : -1}
      disabled={composerDisabled}
      onMouseDown={(event) => event.preventDefault()}
      onKeyDown={noteCompactToggleKey}
      onKeyUp={releaseCompactToggleKey}
      onClick={(event) => {
        if (!compactPlusOut) return;
        toggleCompactToolDrawer({ keyboard: takeCompactToggleKeyActivation(event) });
      }}
    >
      <NekoIcon name="plus" className="compact-input-tool-plus-icon" />
      <span className="compact-input-tool-plus-dot" aria-hidden="true" />
    </button>
  ) : null;

  // 聊天条左边的毛线球：点一下收成小球（拉线头，见 compactYarnFold.ts），收到一半再点就掉头；按住拖>6px=拖动整条。
  // 复用与右侧圆钮对偶的 origin-drag 手势：data-compact-no-drag 让宿主被动 hit-test 不重复起拖，
  // 真正拖拽经 neko:compact-surface-drag-grab 交宿主接管（web: startDrag / Electron: preload 原生窗口拖拽）。
  // 球本身的小动作：鼠标真的移上来时滚小半圈，按住捏扁一点，拖着整条走时朝拖的方向倾。
  const compactMinimizeLabel = i18n('chat.compactCollapseToBall', 'Collapse into a ball');
  const compactMinimizeButton = (
    <button
      type="button"
      className="compact-chat-minimize-ball"
      ref={compactBallRef}
      aria-label={compactMinimizeLabel}
      // 收放中不挂提示：球从小球放回条里时停在没动过的鼠标底下，浏览器会补一次移入，不能因此冒出「收成小球」
      data-neko-tooltip={compactCollapsing ? undefined : compactMinimizeLabel}
      data-neko-tooltip-variant="compact-tool"
      data-neko-tooltip-placement="top"
      data-compact-no-drag="true"
      data-compact-hit-region="true"
      data-compact-hit-region-id="input:minimize"
      data-compact-hit-region-kind="input-minimize"
      onPointerDown={(event) => {
        // 先接上这次拖动（它会先了结上一次没收到松手的，顺带松开球），再捏
        beginCompactToolOriginDrag(event);
        if (event.pointerType !== 'mouse' || event.button === 0) compactYarnFold.press(true);
      }}
      onLostPointerCapture={() => compactYarnFold.press(false)}
      onPointerMove={(event) => {
        // 鼠标真的动了才算「移上来」：条从小球展开回来、球停在没动过的鼠标底下时不自己滚
        if (event.pointerType === 'mouse' && !event.buttons && (event.movementX || event.movementY)
          && !compactBallHoveredRef.current) {
          compactBallHoveredRef.current = true;
          compactYarnFold.hover();
        }
        updateCompactToolOriginDrag(event);
      }}
      onPointerLeave={() => { compactBallHoveredRef.current = false; }}
      onPointerUp={(event) => {
        compactYarnFold.press(false);
        endCompactToolOriginDrag(event);
      }}
      onPointerCancel={(event) => {
        compactYarnFold.press(false);
        endCompactToolOriginDrag(event);
      }}
      onClick={() => {
        // 拖动后补发的 click 已在 origin-drag 里置位抑制，这里消费掉；仅「无拖动的纯点按」收放。
        if (compactToolOriginSuppressClickRef.current) {
          compactToolOriginSuppressClickRef.current = false;
          return;
        }
        // onCompactMinimizeRequest 是可选 prop：真正把 surfaceMode 切到 'minimized' 的是宿主。
        // 宿主没传回调时不收（不然条会卡在收了一半的样子，CodeRabbit Major）。
        if (!onCompactMinimizeRequest) {
          return;
        }
        // 真要开始收时才收工具、收她的全文、收历史区：被当成双击第二下丢掉的那一下什么都不动。
        // 这几样一收外框就该变矮，但收放期间外框钉在点球这一刻的样子（compactYarnFold），由控制器自己从整块收到一行
        compactYarnFold.toggle(() => {
          clearActiveAvatarToolSelection();
          closeCompactToolDrawer();
          setCompactSpeechExpandedState(false, { quiet: true });
          // #3 折叠时若历史区已开，触发其收回动画（与折叠并行，不阻塞）。
          // 用 persist:false：只播收回动画、不把「关闭」写进偏好；并记下恢复后重开。
          if (compactExportHistoryOpen) {
            compactHistoryReopenAfterRestoreRef.current = true;
            closeCompactExportHistory({ persist: false });
          }
        });
      }}
    >
      <span
        className="compact-chat-minimize-ball-icon"
        ref={compactBallIconRef}
        aria-hidden="true"
      />
      <svg className="compact-chat-minimize-ball-tail" ref={compactYarnTailRef} aria-hidden="true" focusable="false" width="1" height="1" />
    </button>
  );

  const compactToolPopoverVisible = compactToolPopoverId !== null
    && compactDrawerShown
    && !compactToolbarEditingShown
    && !compactToolbarGuideActive
    && !composerDisabled
    && compactToolbarIds.slice(0, compactToolbarLayout.count).includes(compactToolPopoverId);
  useEffect(() => {
    if (compactToolPopoverId !== null && !compactToolPopoverVisible) {
      setCompactToolPopoverId(null);
    }
  }, [compactToolPopoverId, compactToolPopoverVisible]);

  const handleCompactMiniGameSelect = (game: MiniGameLaunchType) => {
    onMiniGameLaunch?.(game);
    setCompactToolPopoverId(null);
    closeCompactToolDrawer();
    guardCompactPointerHard();
  };
  const handleCompactWatchTogetherLaunch = (request: WatchTogetherLaunchRequest) => {
    onWatchTogetherLaunch?.(request);
    setCompactToolPopoverId(null);
    closeCompactToolDrawer();
    guardCompactPointerHard();
  };

  let compactToolPopoverSpec: CompactToolPopoverSpec | null = null;
  if (compactToolPopoverVisible && compactToolPopoverId === 'play') {
    const playTitle = i18n('chat.toolDrawerPlay', 'Play together');
    compactToolPopoverSpec = {
      id: 'play',
      title: playTitle,
      ariaLabel: playTitle,
      className: 'compact-tool-pop--play',
      autoFocus: compactToolPopoverFromKeyboard ? 'first' : 'none',
      content: <PlayTogetherPopoverContent onSelect={handleCompactMiniGameSelect} />,
    };
  } else if (compactToolPopoverVisible && compactToolPopoverId === 'watch') {
    const watchTitle = i18n('chat.toolDrawerWatch', 'Watch together');
    compactToolPopoverSpec = {
      id: 'watch',
      title: watchTitle,
      ariaLabel: watchTitle,
      className: 'compact-tool-pop--watch',
      autoFocus: 'input',
      titleAction: (
        <button
          className="nk-btn nk-btn--tonal nk-btn--sm compact-tool-pop-open-scene"
          type="button"
          data-watch-action="open"
          onClick={() => handleCompactWatchTogetherLaunch({ mode: 'open' })}
        >
          {i18n('chat.watchPopoverOpenScene', 'Open library')}
        </button>
      ),
      content: <WatchTogetherPopoverContent onLaunch={handleCompactWatchTogetherLaunch} />,
    };
  } else if (compactToolPopoverVisible && compactToolPopoverId === 'sticker') {
    const stickerTitle = compactStickerPopoverView === 'add'
      ? i18n('chat.stickerAddTitle', 'Add sticker')
      : compactStickerPopoverView === 'manage'
        ? i18n('chat.stickerManageTitle', 'Manage stickers')
        : i18n('chat.toolDrawerSticker', 'Stickers');
    compactToolPopoverSpec = {
      id: 'sticker',
      title: stickerTitle,
      ariaLabel: stickerTitle,
      className: 'compact-tool-pop--sticker',
      autoFocus: compactToolPopoverFromKeyboard ? 'first' : 'none',
      suppressBlurCloseRef: stickerFilePickerActiveRef,
      layoutVersion: [
        compactStickerPopoverView,
        compactToolbarStickers.items.length,
        compactToolbarStickers.pendingCount,
        compactToolbarStickers.notice?.key ?? 0,
        compactStickerEditId ?? '',
      ].join(':'),
      titleAction: compactStickerPopoverView === 'grid' ? (
        <button
          type="button"
          className="nk-btn nk-btn--ghost nk-btn--sm compact-sticker-head-btn"
          data-compact-hit-region="true"
          data-sticker-action="open-manage"
          onClick={() => {
            setCompactStickerEditId(null);
            setCompactStickerPopoverView('manage');
          }}
        >
          {i18n('chat.stickerManage', 'Manage')}
        </button>
      ) : compactStickerPopoverView === 'add' ? (
        <button
          type="button"
          className="nk-btn nk-btn--ghost nk-btn--sm compact-sticker-head-btn"
          data-compact-hit-region="true"
          onClick={() => setCompactStickerPopoverView('grid')}
        >
          {i18n('chat.stickerBack', 'Back')}
        </button>
      ) : (
        <button
          type="button"
          className="nk-btn nk-btn--tonal nk-btn--sm compact-sticker-head-btn"
          data-compact-hit-region="true"
          onClick={() => {
            setCompactStickerEditId(null);
            setCompactStickerPopoverView('grid');
          }}
        >
          {i18n('chat.stickerDone', 'Done')}
        </button>
      ),
      content: (
        <CompactStickerPopoverContent
          view={compactStickerPopoverView}
          items={compactToolbarStickers.items}
          visibleItems={compactToolbarStickers.visibleItems}
          customCount={compactToolbarStickers.customCount}
          limits={compactToolbarStickers.limits}
          visionAvailable={compactToolbarStickers.visionAvailable}
          loading={compactToolbarStickers.loading}
          mutating={compactToolbarStickers.mutating}
          loadError={compactToolbarStickers.loadError}
          voiceActive={hostStickerTurnFlags.voiceActive}
          visitActive={visitActiveForSticker}
          pendingCount={compactToolbarStickers.pendingCount}
          pendingWaitingSpeech={compactToolbarStickers.pendingWaitingSpeech}
          notice={compactToolbarStickers.notice}
          initialEditId={compactStickerEditId}
          onChangeView={(nextView, editId) => {
            setCompactStickerEditId(editId ?? null);
            setCompactStickerPopoverView(nextView);
          }}
          onClearNotice={compactToolbarStickers.clearNotice}
          onRetryLoad={() => void compactToolbarStickers.refresh()}
          onSelectSticker={(item) => {
            if (compactToolbarStickers.queueStickerSend(item)) {
              restoreCompactExportHistoryToBottomForOutgoingMessage();
            }
          }}
          onFlushPendingNow={() => {
            compactToolbarStickers.flushPending();
          }}
          onUploadSticker={compactToolbarStickers.uploadSticker}
          onEditSticker={compactToolbarStickers.editSticker}
          onDeleteSticker={compactToolbarStickers.removeSticker}
          onMoveSticker={compactToolbarStickers.moveSticker}
          onToggleBuiltinHidden={compactToolbarStickers.toggleBuiltinHidden}
          onShowNotice={compactToolbarStickers.showNotice}
          onFilePickerActiveChange={(active) => {
            stickerFilePickerActiveRef.current = active;
          }}
        />
      ),
    };
  } else if (compactToolPopoverVisible && compactToolPopoverId && isCompactPluginItemId(compactToolPopoverId)) {
    const pluginId = parseCompactPluginId(compactToolPopoverId);
    const plugin = pluginId ? compactToolbarPlugins.pluginsById.get(pluginId) : undefined;
    if (plugin) {
      const override = compactToolbarPlugins.overrides[plugin.id];
      const feedback = compactToolbarPlugins.feedbackByPlugin[plugin.id] ?? null;
      const hasCustomOverride = Boolean(override && override.mode !== 'auto');
      const toggling = compactToolbarPlugins.busyPlugins.has(plugin.id);
      compactToolPopoverSpec = {
        id: compactToolPopoverId,
        title: plugin.name,
        ariaLabel: plugin.name,
        className: 'compact-tool-pop--plugin',
        autoFocus: compactToolPopoverFromKeyboard ? 'first' : 'none',
        layoutVersion: [
          compactPluginPopoverView,
          feedback?.timestamp ?? 0,
          feedback?.code ?? '',
          override?.mode ?? 'auto',
          override?.entryId ?? '',
          plugin.status,
          compactToolbarPlugins.nekopowerEnabled ? '1' : '0',
        ].join(':'),
        titleAction: (
          <div className="compact-plugin-pop-head-actions">
            {hasCustomOverride ? (
              <span className="compact-plugin-mode-chip is-user">
                {i18n('chat.toolbarPluginModeCustomBadge', 'Custom')}
              </span>
            ) : null}
            {compactPluginPopoverView === 'mode' ? (
              <button
                type="button"
                className="compact-plugin-pop-icon-btn"
                data-plugin-popover-action="back-quick"
                aria-label={i18n('chat.toolbarPluginBackToQuick', 'Back to quick actions')}
                onClick={() => setCompactPluginPopoverView('quick')}
              >
                <NekoIcon name="chev-left" />
              </button>
            ) : (
              <button
                type="button"
                className="compact-plugin-pop-icon-btn"
                data-plugin-popover-action="open-mode"
                aria-label={i18n('chat.toolbarPluginConfigureMode', 'Configure {{name}} click action', { name: plugin.name })}
                onClick={() => setCompactPluginPopoverView('mode')}
              >
                <NekoIcon name="gear" />
              </button>
            )}
          </div>
        ),
        content: (
          <CompactPluginPopoverContent
            plugin={plugin}
            view={compactPluginPopoverView}
            nekopowerEnabled={compactToolbarPlugins.nekopowerEnabled}
            override={override}
            toggling={toggling}
            enablingNekoPower={compactToolbarPlugins.enablingNekoPower}
            busyEntries={compactToolbarPlugins.busyEntries}
            feedback={feedback}
            onRunQuickAction={(id, entryId) => {
              void handleCompactPluginRunAction(id, entryId);
            }}
            onTogglePlugin={(id, nextEnabled) => {
              void handleCompactPluginToggle(id, nextEnabled);
            }}
            onOpenPanel={openCompactPluginPanel}
            onEnableNekoPower={() => {
              void compactToolbarPlugins.enableNekoPower(plugin.id);
            }}
            onSelectOverride={compactToolbarPlugins.setOverride}
          />
        ),
      };
    }
  }

  const compactToolHangersNode = isCompactSurface && !catLocalTextOnly && !theaterActive ? (
    <CompactToolHangers
      open={compactDrawerShown}
      layout={compactToolbarLayout}
      glassTop={compactGlassTop}
      entries={compactToolbarEntries}
      ids={compactToolbarIds}
      candidates={compactToolbarCandidateIds}
      heldId={activeAvatarToolId}
      editing={compactToolbarEditingShown}
      editable={compactToolbarEditable}
      focusFirstOnOpen={focusFirstCompactToolOnOpen}
      onIdsChange={handleCompactToolbarChange}
      onEditingChange={handleCompactToolbarEditingChange}
      popover={compactToolPopoverSpec}
      onPopoverClose={() => {
        compactPluginIntentSeqRef.current += 1;
        setCompactStickerEditId(null);
        setCompactStickerPopoverView('grid');
        setCompactToolPopoverId(null);
      }}
      onPopoverReserveChange={setCompactPopoverReserve}
      externalHint={compactExternalHint}
      onManageProps={(rect) => {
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
  ) : null;

  // 她的话：和你的话共用中间那一行。同一个元素在条里、上沿外面的小字之间连续地移动、缩小；
  // 放不下时鼠标停一会儿往上长成全文。它不接点击（点这一行是下面那颗透明的「点进去打字」），只有展开着、或者是上沿的小字时接鼠标。
  const compactSpeechTickerInteractive = compactSpeechPosition === 'ticker' && compactSpeechOverflowing;
  // 她那一行变成能点 / 展开（带上几何标记），或者不再能点：宿主上报的可点范围要加上或去掉它
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const frameId = window.requestAnimationFrame(() => {
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    });
    return () => window.cancelAnimationFrame(frameId);
  }, [compactSpeechExpanded, compactSpeechTickerInteractive, isCompactSurface]);
  const compactSpeechNode = isCompactSurface ? (
    <div
      ref={compactSpeechRef}
      className="compact-chat-speech nk-voice"
      data-speech-position={compactSpeechPosition}
      data-speech-tone={compactSpeechTone}
      data-speech-content={compactSpeechDots ? 'dots' : 'text'}
      data-speech-view={compactSpeechView}
      data-speech-expanded={compactSpeechExpanded ? 'true' : undefined}
      data-compact-geometry-owner={compactSpeechTickerInteractive || compactSpeechExpanded ? 'surface' : undefined}
      data-compact-geometry-item={compactSpeechTickerInteractive || compactSpeechExpanded ? 'speech' : undefined}
      data-compact-no-drag={compactSpeechExpanded ? 'true' : undefined}
      tabIndex={compactSpeechTickerInteractive ? 0 : -1}
      onMouseDown={(event) => {
        // 展开着的时候点一下仍然是「点进去打字」
        if (compactSpeechPositionRef.current !== 'inline') return;
        event.preventDefault();
        if (compactTextEntryLocked || composerHidden) return;
        if (effectiveCompactChatState === 'input') compactInputRef.current?.focus({ preventScroll: true });
        else requestCompactChatState('input');
      }}
      onFocus={() => {
        compactSpeechKeyboardExpandRef.current = true;
        setCompactSpeechExpandedState(true, { quiet: true });
      }}
      onBlur={() => {
        compactSpeechKeyboardExpandRef.current = false;
        setCompactSpeechExpandedState(false, { quiet: true });
      }}
    >
      <span className="compact-chat-speech-label" aria-hidden="true" />
      <span className="compact-chat-speech-view">
        <span className="compact-chat-speech-line">
          <span
            ref={compactPreviewTextRef}
            className="compact-chat-capsule-text"
            data-reply-tail-caption-turn-id={compactSpeechHidesOldTurn ? undefined : compactMessagePreview?.turnId}
            data-compact-preview-streaming={compactPreviewIsStreaming ? 'true' : 'false'}
            data-compact-preview-scrollable={compactPreviewAllowsScroll ? 'true' : 'false'}
          >
            {compactSpeechHidesOldTurn ? compactEmptyStateText : compactPreviewDisplayContent}
          </span>
        </span>
        <span
          className="compact-chat-speech-scroll"
          onScroll={(event) => {
            const scroll = event.currentTarget;
            const view = scroll.parentElement;
            if (!view) return;
            const over = scroll.scrollHeight - scroll.clientHeight > 1;
            view.style.setProperty('--compact-speech-fade-t', over && scroll.scrollTop > 1 ? '10px' : '0px');
            view.style.setProperty('--compact-speech-fade-b', over && scroll.scrollTop + scroll.clientHeight < scroll.scrollHeight - 1 ? '10px' : '0px');
          }}
        >
          <span className="compact-chat-speech-wrap" aria-hidden="true">
            {compactSpeechHidesOldTurn ? compactEmptyStateText : compactPreviewDisplayText}
          </span>
        </span>
      </span>
      <span className="compact-chat-speech-dots" aria-hidden="true"><i /><i /><i /></span>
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
            >
              <NekoIcon name="x" className="composer-attachment-remove-icon" />
            </button>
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
      data-compact-choice-placement={isCompactSurface ? compactChoiceLayerPlacement : undefined}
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
                    // 离条最近的先出来：在上方时最下面那个离条最近
                    style={{ '--compact-choice-order': compactChoiceLayerPlacement === 'above' ? Math.min(3, visibleGalgameStyleOptions.length) - 1 - index : index } as CSSProperties}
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
                        let hostResult: unknown;
                        if (theaterOptionsVisible) {
                          // 小剧场推荐输入是“点击即提交”的快捷动作，不写入胶囊输入框草稿。
                          onTheaterSuggestedInputSelect?.(option.text);
                        } else {
                          hostResult = onGalgameOptionSelect?.(option);
                        }
                        noteCompactSubmit({ hostResult });
                        requestCompactChatState('default');
                      } finally {
                        requestAnimationFrame(() => { submittingRef.current = false; });
                      }
                    }}
                  >
                    <span className="composer-galgame-option-label" aria-hidden="true">{option.label}</span>
                    <span className="composer-galgame-option-text">
                      <span className="composer-galgame-option-text-inner">{option.text}</span>
                    </span>
                  </button>
                ))
              : visibleGalgameStyleLoading
                ? ['A', 'B', 'C'].map((label, index) => (
                    <button
                      key={label}
                      type="button"
                      className="composer-galgame-option is-placeholder"
                      style={{ '--compact-choice-order': compactChoiceLayerPlacement === 'above' ? 2 - index : index } as CSSProperties}
                      disabled
                      tabIndex={-1}
                    >
                      <span className="composer-galgame-option-label" aria-hidden="true">{label}</span>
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
                  noteCompactSubmit({ awaitReply: false });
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
                    noteCompactSubmit();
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
      // 选项被迫在上方时，历史整体让到选项上面（--compact-choice-above-reserve），不再被选项盖住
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
      <span className="compact-history-visibility-handle-seg compact-history-visibility-handle-seg-left" aria-hidden="true" />
      <span className="compact-history-visibility-handle-seg compact-history-visibility-handle-seg-right" aria-hidden="true" />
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
      data-compact-tool-layer-open={isCompactSurface && compactDrawerShown ? 'true' : 'false'}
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
        // 摆哪几个在「整理」里直接拖，这里只管自己做的那些：改、删、新做一个
        mode="library"
        activeToolIds={COMPACT_MANAGER_NO_SLOTS}
        availableTools={localAvatarToolCatalog.items}
        runnableToolIds={localAvatarToolCatalog.registry.validIds}
        anchorRect={avatarToolManagerAnchorRect}
        onSave={() => setAvatarToolManagerOpen(false)}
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
                  className="compact-chat-surface-shell"
                  ref={compactInputShellRef}
                  data-compact-chat-state={effectiveCompactChatState}
                  data-compact-tool-layer-open={compactDrawerShown ? 'true' : 'false'}
                  data-compact-tool-editing={compactToolbarEditingShown ? 'true' : undefined}
                  data-compact-grow-direction={compactGrowDirection}
                  data-compact-tall={compactGeometry.tall ? 'true' : undefined}
                  data-compact-focused={compactInputFocused ? 'true' : undefined}
                  data-compact-keyboard-focus={compactInputFocused && compactKeyboardModality ? 'true' : undefined}
                  data-compact-has-mic={compactMicShown ? 'true' : undefined}
                  data-compact-narrow={compactNarrow ? 'true' : undefined}
                  data-compact-guarded={compactPointerGuarded ? 'true' : undefined}
                  // 录语音消息时输入区也算禁用（ChatWindowRoot 传下来的），但这一条正在用（计时、取消、停止并发送），
                  // 这一项不挂「被锁住」的样子：那个样子会把整条压成半透明。别的来源的锁（引导、剧场、宿主锁输入）照旧挂
                  data-compact-locked={(audioMessageActive ? compactEntryLockedBeyondComposer : compactTextEntryLocked) ? 'true' : undefined}
                  data-compact-voice={composerHidden ? 'true' : undefined}
                  style={{ ...compactSurfaceShellStyle, ...compactSurfaceGeometryStyle }}
                  onFocusCapture={() => setCompactFocusWithin(true)}
                  onBlurCapture={() => {
                    window.setTimeout(() => {
                      const shell = compactInputShellRef.current;
                      setCompactFocusWithin(!!shell && document.activeElement instanceof Node && shell.contains(document.activeElement));
                    }, 0);
                    if (effectiveCompactChatState === 'input') scheduleCompactInputCollapse();
                  }}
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
                    ref={compactFrameRef}
                    data-compact-geometry-item={effectiveCompactChatState === 'input' ? 'input' : 'capsule'}
                    data-compact-geometry-owner="surface"
                    data-compact-drag-surface="true"
                    data-audio-message-active={audioMessageActive ? 'true' : undefined}
                    data-compact-chat-state={effectiveCompactChatState}
                    data-compact-input-multiline={compactTextInputVisible && compactInputRows > 1 ? 'true' : undefined}
                    data-compact-tall={compactGeometry.tall ? 'true' : undefined}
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
                    {/* 玻璃里会被圆角裁掉的那一层：附件、打字框（往上、往下长时由玻璃把它们露出来） */}
                    <span className="compact-chat-surface-refract" aria-hidden="true" />
                    {/* 收放时晴窗玻璃鼓开的那一道斜光（星辉里 --nk-sheen-a 是 0，看不见） */}
                    <span className="compact-chat-fold-sheen" aria-hidden="true" />
                    {/* 收放时的线、线头末端的小圈、玻璃的描边（在球下面；每帧由 compactYarnFold 画） */}
                    <svg className="compact-chat-yarn-fold" ref={compactYarnUnderRef} aria-hidden="true" focusable="false" width="1" height="1" />
                    <div className="compact-chat-surface-clip">
                    {composerAttachmentPreviewNode}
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
                          onScroll={updateCompactInputScrollMask}
                          onFocus={() => {
                            setCompactInputFocused(true);
                            // Tab 走到这一行：她的话放不下时同样展开
                            if (compactKeyboardModality) {
                              compactSpeechKeyboardExpandRef.current = true;
                              setCompactSpeechExpandedState(true, { quiet: true });
                            }
                          }}
                          onChange={(event) => {
                            if (compactTextEntryLocked) return;
                            if (theaterActive) {
                              setTheaterDraft(event.target.value);
                            } else if (catLocalTextOnly) {
                              setCatDraft(event.target.value);
                            } else {
                              setDraft(event.target.value);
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
                            setCompactInputFocused(false);
                            if (compactSpeechKeyboardExpandRef.current) {
                              compactSpeechKeyboardExpandRef.current = false;
                              setCompactSpeechExpandedState(false, { quiet: true });
                            }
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
                        {/* 「点进去打字」：盖在她那一行上的透明按钮。她的话本身画在玻璃外面那一层（compactSpeechNode），这样能移到条的上沿外面 */}
                        <button
                          className="compact-chat-capsule-button"
                          type="button"
                          data-compact-hit-region="true"
                          data-compact-hit-region-id="capsule:text"
                          data-compact-hit-region-kind="capsule-text"
                          aria-label={(compactSpeechHidesOldTurn ? compactEmptyStateText : compactPreviewText) || inputPlaceholder}
                          disabled={compactTextEntryLocked}
                          onClick={() => {
                            if (composerHidden) return;
                            if (compactTextEntryLocked) return;
                            requestCompactChatState('input');
                          }}
                        >
                          {compactMessagePreview?.isAssistant && !compactSuppressAssistantFallback && compactPreviewDisplayText
                            && !compactSpeechHidesOldTurn ? (
                            <ScreenObservationExposure messages={messages} turnId={compactMessagePreview.turnId}
                              onAction={onMessageAction} />
                          ) : null}
                        </button>
                      </>
                    )}
                    </div>
                    {/* 点按毛线球收成小球，按住拖动整条。 */}
                    {compactMinimizeButton}
                    <span className="compact-chat-ball-divider" aria-hidden="true" />
                    {!composerHidden && audioMessageControl}
                    {compactInputToolToggleButton}
                    {compactInputToolPlusButton}
                    {composerHidden ? (
                      <span className="compact-voice-listen" aria-hidden="true"><i /><i /><i /></span>
                    ) : null}
                    {compactToolbarEditingShown ? (
                      <div className="compact-tool-edit-hint">
                        {/* 条窄到只剩一两个字的地方时不写提示，只留个数 */}
                        <span className="compact-tool-edit-hint-text">
                          {compactSurfaceMeasuredWidth >= 260
                            ? i18n('chat.toolbarEditHint', 'Drag to move, tap to take off')
                            : ''}
                        </span>
                        <span className="compact-tool-edit-hint-count nk-num">
                          {compactToolbarIds.length} / {COMPACT_TOOLBAR_MAX_ITEMS}
                        </span>
                      </div>
                    ) : null}
                  </div>
                  {compactSpeechNode}
                  {compactToolHangersNode}
                </div>
              ) : null}
            </form>
          </footer>
        ) : null}
      </section>
    </main>
  );
}
