import { practiceHistory, usePractice } from './practice';
import BrowserPairing, { openBrowserPairing } from './browser/BrowserPairing';
import { ChatScreenVisibilityProvider, useChatScreenVisibility } from './messages/ChatScreenVisibility';
import { MinimizedChatMessageReport } from './messages/MinimizedChatMessageReport';
import { PowerDetailContext } from './messages/PowerDetailContext';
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
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { useReplyTailPresentation } from './messages/useReplyTailPresentation';
import {
  CompactAskOrRecommendationPrompt,
  NekoPowerAskWaitingReport,
} from './compact/prompts/CompactNekoPowerAskPrompt';
import { useNekoPowerAskDrafts } from './messages/blocks/NekoPowerAskBlock';
import ScreenObservationExposure from './messages/ScreenObservationExposure';
import MiniGameInvitePrompt from './messages/invitations/MiniGameInvitePrompt';
import { SeatReplyHint, seatReplyCopy } from './composer/SeatReplyHint';
import { isStoryPrompt, storyActionIds, useAfterChat } from './composer/AfterChatIdeas';
import { useMiniGameInviteResolutionRecorder } from './messages/invitations/miniGameInviteResolutions';
import AvatarToolItemManager, { type AvatarToolManagerAnchorRect } from './avatar-tools/manager/AvatarToolItemManager';
import FullChatSurface from './FullChatSurface';
import AudioMessageComposer, { useAudioMessageComposer } from './composer/AudioMessageComposer';
import NekoTooltipLayer from './ui/NekoTooltipLayer';
import AvatarToolVisuals from './avatar-tools/presentation';
import { useAvatarToolRuntime } from './avatar-tools/runtime';
import { useLocalAvatarToolCatalog } from './avatar-tools/useLocalAvatarToolCatalog';
import { readCompactMotionMs } from './compact/compactMotion';
import { COMPACT_TOOLBAR_MAX_ITEMS } from './compact/toolbar/compactToolbarItems';
import { NekoIcon } from './ui/NekoIcon';
import { LifePage, LifeSurface } from './life/LifeSurface';
import { createCompactPointerGuard, type CompactPointerGuard } from './compact/compactPointerGuard';
import {
  COMPACT_SURFACE_LINE_HEIGHT,
  getCompactSurfaceGeometry,
  type CompactGrowDirection,
} from './compact/layout/compactSurfaceLayout';
import { useFocusGlow } from './ui/useFocusGlow';
import { useGuideChatButtonLock } from './composer/useGuideChatButtonLock';
import { claimOrdinaryDraftRestore } from './composer/theaterDraftRestore';
import { i18n } from './i18n';
import type { ChatCaptionSlice, ChatStore, ChatStoreSlices, ChatTurnLifecycleSlice } from './chat-store';
import { shallowEqualObject, useChatStoreSelector } from './useChatStore';
import type {
  ChatMessage,
  MessageAction,
  ChatWindowSchemaProps,
  ComposerSubmitPayload,
  ComposerAttachment,
  AvatarInteractionPayload,
  AvatarToolStatePayload,
  CompactChatState,
  GalgameOption,
  ChoiceOption,
  ChoicePromptSource,
  TheaterPresentation,
  MiniGameLaunchType,
  WatchTogetherLaunchRequest,
  StickerBatchSubmitPayload,
  StickerOptimisticUpdatePayload,
} from './message-schema';
import { getAvatarToolItemLabel, type AvatarToolItem } from './avatar-tools/selection';
import { getEffectiveCompactChatState, pinCompactInputToEnd } from './compact/state-helpers';
import {
  COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS,
  COMPACT_MANAGER_NO_SLOTS,
  COMPACT_PLUS_OUT_MIN_WIDTH,
} from './compact/constants';
import { getCompactMessagePreview } from './compact/message-preview';
import { useCompactCaption, type CompactCaption } from './compact/useCompactCaption';
import { useSpeechRevealTicker } from './compact/useSpeechRevealTicker';
import { isDesktopCompactSurfaceLayoutActive } from './compact/layout/desktop-layout';
import { useCompactSurfaceResize } from './compact/layout/useCompactSurfaceResize';
import { useCompactHistoryResize } from './compact/history/useCompactHistoryResize';
import { useCompactChoicePlacement } from './compact/layout/useCompactChoicePlacement';
import { useCompactGeometryAndGrowth } from './compact/layout/useCompactGeometryAndGrowth';
import { useCompactSurfaceDrag } from './compact/layout/useCompactSurfaceDrag';
import { useCompactHistory } from './compact/history/useCompactHistory';
import { useCompactYarnFold } from './compact/fold/useCompactYarnFold';
import { CompactInlineExportHistory } from './compact/history/CompactInlineExportHistory';
import { useCompactEnterCycle, CompactComposerBar } from './compact/CompactComposerBar';
import { useCompactSendFeedback } from './compact/useCompactSendFeedback';
import { useCompactSpeechPresentation } from './compact/useCompactSpeechPresentation';
import { CompactMessageStream } from './compact/CompactMessageStream';
import { useCompactToolDrawer } from './compact/toolbar/useCompactToolDrawer';
import { useCompactToolPlacement } from './compact/toolbar/useCompactToolPlacement';
import { CompactToolDrawer } from './compact/toolbar/CompactToolDrawer';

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

export { COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS, getCompactMessagePreview };

const defaultMessages: ChatMessage[] = [];

// 省略号一出现就得能滚：门槛和末尾留白都和样式库的悬停滚动（static/neko-ui.js）一样
const COMPOSER_OPTION_MARQUEE_MIN_DISTANCE = 1;
const COMPOSER_OPTION_MARQUEE_MIN_DURATION_MS = 1400;
const COMPOSER_OPTION_MARQUEE_MAX_DURATION_MS = 12000;
const COMPOSER_OPTION_MARQUEE_PIXELS_PER_SECOND = 96;
const COMPOSER_OPTION_MARQUEE_END_PADDING = 28;

type ToolIconItem = AvatarToolItem;

function getToolItemLabel(item: ToolIconItem): string {
  return getAvatarToolItemLabel(item);
}

// The root owns the draft even while the compact controls are folded away.
// Retire the old host only on unmount or host replacement, not between phases.
function useAudioMessageActivity(
  audioComposer: ReturnType<typeof useAudioMessageComposer>,
  onAudioMessageActiveChange: ChatWindowProps['onAudioMessageActiveChange'],
) {
  const reportedActive = useRef(false);
  useEffect(() => {
    reportedActive.current = audioComposer.active;
    onAudioMessageActiveChange?.(audioComposer.active, audioComposer.phase);
  }, [audioComposer.active, audioComposer.phase, onAudioMessageActiveChange]);
  useEffect(() => () => {
    if (reportedActive.current) onAudioMessageActiveChange?.(false, 'idle');
  }, [onAudioMessageActiveChange]);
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
    // The direct mount path can receive props from a previous desktop host.
    compactToolDrawerOpenRequest: props.compactToolDrawerOpenRequest === undefined
      ? props.compactToolFanOpenRequest : props.compactToolDrawerOpenRequest,
    audioMessageControl, audioMessageActive: audioComposer.active,
  };
  const {
    chatSurfaceMode: _fullOmitChatSurfaceMode,
    compactChatState: _fullOmitCompactChatState,
    compactMinimizeCancelSeq: _fullOmitCompactMinimizeCancelSeq,
    compactUnfoldFrom: _fullOmitCompactUnfoldFrom,
    compactInputLocked: _fullOmitCompactInputLocked,
    goodbyeComposerHidden: _fullOmitGoodbyeComposerHidden,
    compactToolDrawerOpenRequest: _fullOmitCompactToolDrawerOpenRequest,
    compactToolFanOpenRequest: _fullOmitCompactToolFanOpenRequest,
    compactHistoryOpenRequest: _fullOmitCompactHistoryOpenRequest,
    onCompactChatStateChange: _fullOmitCompactChatStateChange,
    onCompactMinimizeRequest: _fullOmitCompactMinimizeRequest,
    onCompactUnfoldPainted: _fullOmitCompactUnfoldPainted,
    onExportConversationClick: _fullOmitExportConversationClick,
    ...fullSurfaceRestProps
  } = surfaceProps;
  useAudioMessageActivity(audioComposer, props.onAudioMessageActiveChange);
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
        <LifePage>
          {props.chatSurfaceMode === 'full'
            ? <FullChatSurface {...fullSurfaceRestProps} chatSurfaceMode="full" />
            : <CompactChatApp {...surfaceProps} />}
        </LifePage>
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
      compactToolDrawerOpenRequest={extensions.avatarToolRequests.compactToolDrawerOpenRequest}
      compactHistoryOpenRequest={extensions.avatarToolRequests.compactHistoryOpenRequest}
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
  useAudioMessageActivity(audioComposer, dispatch.onAudioMessageActiveChange);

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
      <LifePage>
        <StoreSurfaceDispatcher store={store} captionManagedByStore={captionManagedByStore} />
      </LifePage>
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

function refreshCompactChoiceGeometry() {
  window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
}

function CompactChatApp(ordinary: CompactChatAppProps) {
  const practice = usePractice('compact');
  const practiceLabel = practice ? i18n('tutorial15.practice', 'Local practice') : '';
  const props: CompactChatAppProps = practice ? {
    ...practice.props, chatSurfaceMode: 'compact', compactChatState: 'input', inputPlaceholder: practiceLabel,
    // The native host can still be expanding the yarn ball while practice starts.
    compactMinimizeCancelSeq: ordinary.compactMinimizeCancelSeq,
    compactUnfoldFrom: ordinary.compactUnfoldFrom,
    onCompactUnfoldPainted: ordinary.onCompactUnfoldPainted,
  } : ordinary;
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
    removeAttachmentButtonAriaLabel = i18n('chat.removePendingImage', 'Remove image'),
    failedStatusLabel = i18n('chat.messageFailed', 'Failed'),
    // 只有完整聊天窗用；聊天条上点歌的名字牌用更短的 chat.toolDrawerJukebox
    jukeboxButtonLabel: _jukeboxButtonLabel,
    translateEnabled = false,
    galgameModeEnabled = false,
    galgameOptions = [],
    galgameOptionsLoading = false,
    galgameToggleButtonLabel = i18n('chat.galgameToggle', 'GalGame Mode'),
    galgameLoadingLabel = i18n('chat.galgameLoading', 'Generating options...'),
    theaterPresentation = { active: false, phase: 'inactive' } as TheaterPresentation,
    onMessageAction,
    onComposerRemoveAttachment,
    onComposerSubmit,
    onTheaterSubmit,
    onAvatarInteraction,
    onAvatarToolStateChange,
    // Retained for host API compatibility; export lives outside the compact
    // surface now, so this handler is currently unused (the `_` prefix opts it
    // out of unused-var lint).
    onExportConversationClick: _onExportConversationClick,
    onGalgameOptionSelect,
    onTheaterSuggestedInputSelect,
    onTheaterEnd,
    choicePrompt = null,
    onChoiceSelect,
    visitBar = null,
    onVisitBarAction,
    compactHistoryOpenRequest = null,
    onCompactChatStateChange,
    onCompactMinimizeRequest,
    onCompactUnfoldPainted,
    compactUnfoldFrom = null,
    rollbackDraft,
    _rollbackKey,
    _avatarToolDeactivationKey,
  } = props;
  const { hiddenMessageIds, isMessageHidden } = useChatScreenVisibility();
  const localAvatarToolCatalog = useLocalAvatarToolCatalog();
  const toolIconItems = localAvatarToolCatalog.registry.items;

  const [draft, setDraft] = useState('');
  const [catDraft, setCatDraft] = useState('');
  const [theaterDraft, setTheaterDraft] = useState('');
  const theaterActive = theaterPresentation.active === true;
  const visibleDraft = practice ? practice.s.draft : theaterActive ? theaterDraft : (catLocalTextOnly ? catDraft : draft);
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
  const compactToggleKeyActivationRef = useRef(false);
  const compactInputRef = useRef<HTMLTextAreaElement | null>(null);
  const compactSpeechRef = useRef<HTMLDivElement | null>(null);
  const draftRef = useRef(visibleDraft);
  // 挂着的按钮占了哪一块（开合、排数、往哪边）：选项跟着它让
  const [compactToolbarFootprint, setCompactToolbarFootprint] = useState('');
  // 附件和工具栏共用方向，工具栏展开时随下方空间调整
  const [compactGrowDirection, setCompactGrowDirection] = useState<CompactGrowDirection>('down');
  // 锚线下面还有多少地方（按钮挂着的时候量）
  const [compactRoomBelow, setCompactRoomBelow] = useState(Infinity);
  const compactFrameRef = useRef<HTMLDivElement | null>(null);
  const compactPointerGuardRef = useRef<CompactPointerGuard | null>(null);
  const answeredCandyRef = useRef<{ session: string; options: string } | null>(null);
  const promptPressAtRef = useRef(Infinity);
  const [compactPointerGuarded, setCompactPointerGuarded] = useState(false);
  // Focus 凝神: subtle cognition indicator. Driven by the backend `focus_state`
  // ws message (app-websocket.js → 'neko-focus-state' CustomEvent). Inert by
  // default — the backend only emits it when FOCUS_MODE_ENABLED.
  const [focusActive, setFocusActive] = useState(false);
  // 凝神 thinking-dots: backend pulses `focus_thinking` (app-websocket.js →
  // 'neko-focus-thinking') while a Focus turn thinks-on but hasn't spoken yet.
  const [focusThinking, setFocusThinking] = useState(false);
  const submittingRef = useRef(false);
  const enterCycle = useCompactEnterCycle();
  // An IME commit or an Enter pressed before leaving practice must not
  // submit the restored draft when the corresponding key is released.
  const step = practice?.s.step;
  useLayoutEffect(() => {
    enterCycle.completeComposerEnterCycle();
    enterCycle.composerIsComposingRef.current = false;
  }, [step]);
  const composerExplicitPointerSubmitRef = useRef(false);
  const lastRollbackKeyRef = useRef('');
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
    interactionDisabled: !!practice || guideChatButtonsLocked,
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
  const isCompactSurface = chatSurfaceMode !== 'minimized';
  const ordinaryDrawer = useCompactToolDrawer({
    host: props,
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
    hasAvatarToolManagerAnchor: avatarToolManagerAnchorRect !== null,
    setAvatarToolManagerOpen,
    compactInputShellRef,
    compactInputToolToggleRef,
    compactFrameRef,
    compactGrowDirection,
    setCompactGrowDirection,
    setCompactRoomBelow,
  });
  const drawer = practice ? {
    ...ordinaryDrawer,
    compactToolDrawerOpen:practice.s.drawer,
    compactDrawerShown:practice.s.drawer,
    compactToolbarIds:practice.handles,
    compactToolbarEditingShown:false,
    compactToolbarEditable:false,
    compactToolPopoverId:null,
    toggleCompactToolDrawer:practice.toggle,
  } : ordinaryDrawer;
  const {
    compactToolDrawerOpen,
    compactToolDrawerOpenRef,
    compactToolbarEditing,
    compactSurfaceMeasuredWidth,
    compactToolbarStickersRef,
    compactToolbarIds,
    deleteLocalTool,
    handleAvatarToolEditorResult,
    measureCompactSpaceBelow,
    closeCompactToolDrawer,
    toggleCompactToolDrawer,
    compactDrawerShown,
    compactToolbarEditingShown,
  } = drawer;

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

  // 临时邀请与 Galgame 选项复用同一块胶囊锚点区域；两者同时存在时优先显示邀请，
  // 避免在一个紧凑输入区里叠放两组选项。
  const compactChoiceInteractionsAllowed = !composerHidden && !catLocalTextOnly;
  const story = isStoryPrompt(choicePrompt) ? choicePrompt : null;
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

  const {
    compactSurfaceResizeStateRef,
    getCurrentCompactSurfaceWidth,
    compactSurfaceEffectiveWidth,
    handleCompactSurfaceResizePointerDown,
    handleCompactSurfaceResizePointerMove,
    handleCompactSurfaceResizePointerUp,
    handleCompactSurfaceResizePointerCancel,
  } = useCompactSurfaceResize({ compactInputShellRef, isCompactSurface });
  // 串门工具条使用独立 Portal，不能改变 Galgame 选项原本的上下布局。
  const visitBarVisible = isCompactSurface
    && !catLocalTextOnly
    && !theaterActive
    && !!visitBar
    && (!!visitBar.badge || visitBar.actions.length > 0);
  const ordinaryHistory = useCompactHistory({
    messages:ordinary.messages ?? defaultMessages,
    compactHistoryOpenRequest,
    isMessageHidden,
    theaterActive,
    isCompactSurface,
  });
  const history = practice ? practiceHistory(practice,ordinaryHistory) : ordinaryHistory;
  const {
    compactExportHistoryOpen,
    compactExportHistoryMounted,
    compactExportControlsVisible,
    closeCompactExportHistory,
    restoreCompactExportHistoryToBottomForOutgoingMessage,
    resetCompactExportControls,
  } = history;
  const {
    compactCollapsing,
    compactContentHiddenRef,
    compactBallRef,
    compactBallIconRef,
    compactYarnUnderRef,
    compactYarnTailRef,
    compactBallHoveredRef,
    compactYarnFoldRef,
    compactYarnFold,
    compactHistoryReopenAfterRestoreRef,
  } = useCompactYarnFold({
    chatSurfaceMode,
    compactMinimizeCancelSeq,
    onCompactMinimizeRequest,
    onCompactUnfoldPainted,
    compactUnfoldFrom,
    compactInputShellRef,
    compactInputToolToggleRef,
    compactFrameRef,
    openCompactExportHistory: ordinaryHistory.openCompactExportHistory,
  });

  useEffect(() => {
    if (isCompactSurface) return;
    setAvatarToolManagerOpen(false);
    setAvatarToolManagerAnchorRect(null);
  }, [isCompactSurface]);

  const surfaceModeClassName = `chat-surface-mode-${chatSurfaceMode}`;
  // Ordinary captions continue tracking the real conversation in the background.
  const ordinaryCaption = useCompactCaption({
    storeCaption: ordinary.storeCaption ?? null,
    storeTurnLifecycle: ordinary.storeTurnLifecycle ?? null,
    captionManagedByStore: ordinary.captionManagedByStore ?? false,
    messages: ordinary.messages ?? defaultMessages,
    composerHidden: ordinary.composerHidden ?? false,
    goodbyeComposerHidden: ordinary.goodbyeComposerHidden ?? false,
    hiddenMessageIds,
    isMessageHidden,
    theaterActive,
    guideChatButtonsLocked,
    theaterFreeInputHint,
  });
  // The lesson already times each cue. Let the native compact surface
  // move it to the ticker on input without starting a second reveal timer.
  const cue = practice?.s.cue;
  const practicePreview = cue || (practice?.s.draft ? '' : practiceLabel);
  // A local story can already have been spoken in the scene. Its ordinary
  // compact line remains visible while the two replies are available, even
  // when there is no new streamed assistant turn (e.g. the curtain call).
  const storyCue = story?.story.line || '';
  const timedCue = practice ? cue : storyCue;
  const cueId = story && !practice
    ? [story.sessionId, story.story.node, story.story.turn, story.story.ending ? 'end' : 'ask'].join(':')
    : 'yui-guide-practice-cue';
  const caption: CompactCaption = practice || storyCue ? {
    compactCaptionState: null,
    compactAssistantStreamingGap: null,
    compactMessagePreview: timedCue ? {
      messageId: cueId, turnStartId: cueId,
      text: timedCue, fullText: timedCue, author: 'Yui', isGuide: !!practice, isAssistant: true, isStreaming: true,
    } : null,
    compactSuppressAssistantFallback: false,
    compactPreservedSpeechActive: false,
    compactEmptyStateText: practice ? practiceLabel : ordinaryCaption.compactEmptyStateText,
    compactPreviewText: practice ? practicePreview : storyCue,
    compactPreviewIsStreaming: !!timedCue,
  } : ordinaryCaption;
  const {
    compactCaptionState,
    compactAssistantStreamingGap,
    compactMessagePreview,
    compactSuppressAssistantFallback,
    compactEmptyStateText,
    compactPreviewText,
  } = caption;
  // Prerecorded icebreaker captions are already synchronized to the local
  // player. Show this segment now instead of waiting for streamed TTS.
  const seat = ordinaryCaption.compactCaptionState;
  const seatCue = seat?.turnId?.startsWith('icebreaker-assistant-') &&
    seat.segmentId === seat.turnId + ':yui15-seat' &&
    ordinaryCaption.compactMessagePreview?.turnId === seat.turnId ? seat.text : '';
  const ordinaryReveal = useSpeechRevealTicker({
    isCompactSurface, ...ordinaryCaption,
    compactPreviewIsStreaming: !seatCue && ordinaryCaption.compactPreviewIsStreaming,
  });
  const timedText = practice ? practicePreview : storyCue || seatCue;
  const reveal = practice || seatCue || storyCue ? {
    compactSpeechVisibleLength: timedText.length,
    compactPreviewAllowsScroll: practice ? !!cue : true,
    compactPreviewDisplayText: timedText,
    compactPreviewDisplayContent: timedText,
  } : ordinaryReveal;
  const { compactPreviewDisplayText } = reveal;
  const overflowMenuAriaLabel = i18n('chat.composerOverflowMenu', '更多工具');

  useEffect(() => {
    draftRef.current = visibleDraft;
  }, [visibleDraft]);

  const guardCompactPointerHard = useCallback((only?: (point: { x: number; y: number }) => boolean) => {
    compactPointerGuardRef.current?.guardHard(only);
  }, []);
  const ordinaryFeedback = useCompactSendFeedback({
    composerHidden,
    catLocalTextOnly,
    theaterActive,
    compactAssistantStreamingGap: ordinaryCaption.compactAssistantStreamingGap,
    isCompactSurface,
    compactMessagePreview: ordinaryCaption.compactMessagePreview,
    compactPreviewDisplayText: seatCue || ordinaryReveal.compactPreviewDisplayText,
    guardCompactPointerHard,
  });
  // A recorded answer can start before the outgoing draft has faded.
  // Keep the send stamp, but give the new line its normal position immediately.
  const nextSeatCue = seatCue && ordinaryFeedback.compactAwaitingReply?.baselineTurn !== seat?.turnId;
  const sendFeedback = practice || nextSeatCue || storyCue ? {
    ...ordinaryFeedback, compactSendStamping: !practice && ordinaryFeedback.compactSendStamping,
    compactAwaitingReply: null, compactSpeechHidesOldTurn: false, compactAfterSend: false, compactSpeechDots: false,
  } : ordinaryFeedback;
  const {
    compactSendStamping,
    compactSendStampSeq,
    compactSpeechHidesOldTurn,
    noteCompactSubmit,
    compactSendSettled,
    setCompactSendSettled,
    compactSendPointerLockUntilRef,
  } = sendFeedback;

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
    if (!isCompactSurface) return;
    if (effectiveCompactChatState !== 'input') return;
    if (composerDisabled) return;
    const inputNode = compactInputRef.current;
    if (!inputNode || (practice && practice.action !== 'send')) return;
    if (document.activeElement === inputNode) return;
    inputNode.focus();
    const selectionEnd = inputNode.value.length;
    inputNode.setSelectionRange(selectionEnd, selectionEnd);
  }, [composerDisabled, effectiveCompactChatState, isCompactSurface]);

  const { afterIdeas, activeStory, storySlot, selectStory } = useAfterChat({
    prompt: choicePrompt, onChoiceSelect, submitting: submittingRef,
    input: compactInputRef, hasDraft: draft.length > 0, setDraft,
    requestInput: () => requestCompactChatState('input'),
    busy: !isCompactSurface || !!practice || composerHidden || compactTextEntryLocked || audioMessageActive ||
      catLocalTextOnly || theaterActive || galgameOptionsLoading || galgameOptions.length > 0 ||
      visitBarVisible || composerAttachments.length > 0 || compactToolbarEditingShown || compactDrawerShown ||
      avatarToolManagerOpen || compactExportControlsVisible || compactCollapsing,
  });
  const compactChoiceLayerOpen = isCompactSurface && (compactSurfaceChoicesVisible || !!afterIdeas);
  const {
    compactChoiceLayerRef,
    compactVisitLayerRef,
    compactChoiceLayerPlacement,
    compactChoiceLayoutPending,
    refreshCompactStackPlacement,
  } = useCompactChoicePlacement({
    storyPlacementKey: story && storySlot && isCompactSurface
      ? [story.sessionId, story.story.node, story.story.turn, story.story.ending ? 'end' : 'ask'].join(':')
      : null,
    galgameOptions,
    galgameOptionsLoading,
    choicePrompt,
    compactInputShellRef,
    compactToolbarFootprint,
    compactFrameRef,
    isCompactSurface,
    visitBarVisible,
    compactChoiceLayerOpen,
    compactSpeechRef,
  });

  const requestCompactChatState = useCallback((nextState: CompactChatState) => {
    if (!isCompactSurface) return;
    if (nextState === 'input' && compactTextEntryLocked) return;
    if (!isCompactChatStateControlled) {
      setUncontrolledCompactChatState(nextState);
    }
    onCompactChatStateChange?.(nextState);
  }, [compactTextEntryLocked, isCompactSurface, isCompactChatStateControlled, onCompactChatStateChange]);

  const historyResize = useCompactHistoryResize({
    theaterActive,
    compactExportHistoryMounted,
    isCompactSurface,
    getCurrentCompactSurfaceWidth,
  });

  const compactInputRows = useCompactGeometryAndGrowth({
    composerAttachments,
    visibleDraft,
    measureCompactSpaceBelow,
    compactInputShellRef,
    compactInputRef,
    compactToolDrawerOpen,
    compactToolDrawerOpenRef,
    compactGrowDirection,
    setCompactGrowDirection,
    compactFrameRef,
    activeAvatarToolId,
    isCompactSurface,
    effectiveCompactChatState,
    compactTextInputVisible,
    compactSpeechRef,
  });

  const {
    compactToolOriginDragRef,
    compactToolOriginSuppressClickRef,
    beginCompactToolOriginDrag,
    updateCompactToolOriginDrag,
    endCompactToolOriginDrag,
    suppressCompactToolOriginClickAfterDrag,
  } = useCompactSurfaceDrag(compactYarnFoldRef);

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

  useEffect(() => {
    if (!catLocalTextOnly) return;
    closeCompactToolDrawer();
    setAvatarToolManagerOpen(false);
    resetCompactExportControls();
    clearActiveAvatarToolSelection();
  }, [catLocalTextOnly, clearActiveAvatarToolSelection, closeCompactToolDrawer, resetCompactExportControls]);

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
    if (!isCompactSurface) return;
    if (theaterActive) return;
    if (composerAttachments.length === 0) return;
    if (effectiveCompactChatState === 'input') return;
    requestCompactChatState('input');
  }, [composerAttachments.length, effectiveCompactChatState, isCompactSurface, requestCompactChatState, theaterActive]);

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
    if (practice) return practice.submit(text, submitMethod);
    if (!text && (theaterActive || catLocalTextOnly || composerAttachments.length === 0)) return;
    // 小剧场激活时不能回退到普通聊天；宿主回调尚未就绪时保留草稿等待重试。
    if (theaterActive && !onTheaterSubmit) return;
    if (!story?.story.ending && !theaterActive && !catLocalTextOnly && !composerAttachments.length && openBrowserPairing(text)) {
      setDraft('');
      return;
    }
    submittingRef.current = true;
    let shouldRefocusCompactInput = false;
    try {
      let hostResult: unknown;
      // The first Enter on the ending only releases the story. Keep the
      // same input and draft; a later explicit submit is ordinary chat.
      if (story?.story.ending && !theaterActive && !catLocalTextOnly) {
        shouldRefocusCompactInput = true;
        onComposerSubmit?.({ text, submitMethod, ...storyActionIds(story), storyEnding: true });
        return;
      }
      if (theaterActive) {
        onTheaterSubmit?.(text);
      } else {
        // 发普通文字前先把排队/连发中的贴纸冲刷给后端，由后端按时间序并入本次打断轮
        if (compactToolbarStickersRef.current.pendingCount > 0) {
          compactToolbarStickersRef.current.flushPending({ force: true });
        }
        hostResult = onComposerSubmit?.({
          text, submitMethod,
          ...(activeStory ? storyActionIds(activeStory) : {}),
        });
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

  // ── 防误触（见 compactPointerGuard.ts）─────────────────────────────────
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
      allowFreshPress: target => performance.now() >= promptPressAtRef.current &&
        target instanceof Element && !!compactChoiceLayerRef.current?.contains(target) &&
        !!target.closest('button.composer-choice-option:enabled, [data-story-node] button:enabled'),
      onGuardChange: setCompactPointerGuarded,
    });
    compactPointerGuardRef.current = guard;
    return () => {
      guard.dispose();
      if (compactPointerGuardRef.current === guard) compactPointerGuardRef.current = null;
      setCompactPointerGuarded(false);
    };
  }, [isCompactSurface]);
  const guardCompactPointerSoft = useCallback(() => {
    compactPointerGuardRef.current?.guardSoft();
  }, []);

  const compactChoicesSuspended = compactCollapsing || compactChoiceLayoutPending;
  const previousCompactChoicesSuspendedRef = useRef(false);
  useLayoutEffect(() => {
    const resumed = previousCompactChoicesSuspendedRef.current && !compactChoicesSuspended;
    previousCompactChoicesSuspendedRef.current = compactChoicesSuspended;
    // 移除 inert 不改变尺寸，布局回传和超时恢复都要让宿主重算点击区域。
    if (resumed && compactChoiceLayerOpen) {
      refreshCompactChoiceGeometry();
    }
  }, [compactChoiceLayerOpen, compactChoicesSuspended]);

  // 选项冒出来：鼠标底下可能换成了选项。和选项按钮自己的可点条件一致：加载占位、加载中的旧选项、
  // 输入框禁用时（比如在录音）都是灰的，变成能点的那一刻也算冒出来
  const compactChoicesDisabled = composerDisabled || compactChoicesSuspended;
  const seatReply = choicePromptHasOptions && !compactTextEntryLocked
    ? seatReplyCopy(choicePrompt) : null;
  const compactChoicesClickable = compactChoiceLayerOpen
    && !compactChoicesDisabled
    && (choicePromptHasOptions || (visibleGalgameStyleOptions.length > 0 && !visibleGalgameStyleLoading));
  // Story turns and the second candy question reuse the same hit areas.
  // A settled prompt can accept a fresh press, never an old release.
  const candySession = choicePrompt?.source === 'new_user_icebreaker' &&
    choicePrompt.sessionId?.startsWith('icebreaker-day1-candy-') ? choicePrompt.sessionId : '';
  const candyOptions = candySession ? JSON.stringify(choicePrompt?.options) : '';
  useLayoutEffect(() => {
    const previous = answeredCandyRef.current;
    const hint = choicePrompt?.day1SeatHint;
    const nextCandy = candySession && (hint === 'reply' || hint === 'hide') &&
      previous?.session === candySession && previous.options !== candyOptions;
    if (!compactChoicesClickable || (!story && !nextCandy)) return;
    promptPressAtRef.current = performance.now() + readCompactMotionMs('--nk-t-slow', 560) + 240;
    return () => { promptPressAtRef.current = Infinity; };
  }, [compactChoicesClickable, candySession, candyOptions, choicePrompt?.day1SeatHint,
    story?.sessionId, story?.story.node, story?.story.turn, story?.story.ending]);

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
  useLayoutEffect(() => {
    // Removing a keyed textarea does not dispatch blur in every browser.
    setCompactInputFocused(!!compactInputRef.current && document.activeElement === compactInputRef.current);
    setCompactFocusWithin(!!compactInputShellRef.current?.contains(document.activeElement));
  }, [step]);

  const compactUserTyping = compactTextInputVisible && visibleDraft.length > 0;
  const compactSpeechBlocked = composerHidden || audioMessageActive || compactTextEntryLocked;
  const speech = useCompactSpeechPresentation({
    caption,
    reveal,
    sendFeedback,
    isCompactSurface,
    compactUserTyping,
    compactSpeechBlocked,
    compactInputFocused,
    compactToolbarEditing,
    compactSpeechRef,
    compactContentHiddenRef,
    compactPointerGuardRef,
    compactToolOriginDragRef,
    compactSurfaceResizeStateRef,
    guardCompactPointerSoft,
  });
  const {
    compactSpeechExpanded,
    compactSpeechPosition,
    compactSpeechPositionRef,
    compactSpeechShownRows,
    compactSpeechKeyboardExpandRef,
    setCompactSpeechExpandedState,
    compactSpeechZoneRef,
  } = speech;

  // ── 几何：玻璃多高、往哪边长、文字区右缘让开几颗钮 ────────────────────
  const compactAttachmentsInGlass = isCompactSurface
    && !theaterActive
    && !catLocalTextOnly
    && !composerHidden
    && !audioMessageActive
    && composerAttachments.length > 0;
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
  const toolPlacement = useCompactToolPlacement({
    drawer,
    composerDisabled,
    compactToolbarFootprint,
    setCompactToolbarFootprint,
    compactGrowDirection,
    setCompactGrowDirection,
    compactRoomBelow,
    setCompactRoomBelow,
    isCompactSurface,
    refreshCompactStackPlacement,
    compactGeometry,
    compactTickerLift,
  });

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
      disabled={!!practice}
      aria-label={compactMinimizeLabel}
      // 收放中不挂提示：球从小球放回条里时停在没动过的鼠标底下，浏览器会补一次移入，不能因此冒出「收成小球」
      data-neko-tooltip={practice || compactCollapsing ? undefined : compactMinimizeLabel}
      data-neko-tooltip-variant="compact-tool"
      data-neko-tooltip-placement="top"
      data-compact-no-drag="true"
      data-compact-hit-region={practice ? undefined : 'true'}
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
    if (overflowDistance < COMPOSER_OPTION_MARQUEE_MIN_DISTANCE) return;

    const distance = overflowDistance + Math.min(COMPOSER_OPTION_MARQUEE_END_PADDING, overflowDistance);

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
      {...(compactChoicesSuspended ? { inert: '' } : {})}
      onAnimationEnd={isCompactSurface ? (event) => {
        // 入场位移不会触发 ResizeObserver，动画结束后再量一次最终点击区域。
        if (event.animationName === 'compact-choice-in') refreshCompactChoiceGeometry();
      } : undefined}
      data-chat-surface-mode={chatSurfaceMode}
      data-compact-choice-placement={isCompactSurface ? compactChoiceLayerPlacement : undefined}
    >
      {afterIdeas}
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
                    disabled={compactChoicesDisabled || visibleGalgameStyleLoading}
                    tabIndex={compactChoiceLayerOpen && galgameStyleOptionsVisible ? 0 : -1}
                    onMouseEnter={prepareComposerOptionMarquee}
                    onMouseLeave={clearComposerOptionMarquee}
                    onFocus={prepareComposerOptionMarquee}
                    onBlur={clearComposerOptionMarquee}
                    onClick={() => {
                      if (practice) return practice.activateChoice(option);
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
      {choicePromptHasOptions && (!story || !!storySlot) ? (
        <div
          className={`composer-galgame-slot composer-choice-slot${compactChoiceLayerOpen ? ' is-open' : ''} is-${choicePrompt.source}`}
          data-neko-capture-mask="choices"
          aria-hidden={compactChoiceLayerOpen ? 'false' : 'true'}
          data-choice-source={choicePrompt.source}
          {...storySlot}
        >
          {choicePrompt.source === 'mini_game_invite' ? (
            <MiniGameInvitePrompt key={choicePrompt.sessionId} prompt={choicePrompt} presentation="bubble"
              disabled={compactChoicesDisabled || !compactChoiceLayerOpen} onSelect={(option) => {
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
                data-yui15-reply={storySlot ? index : undefined}
                onMouseDown={storySlot ? event => event.preventDefault() : undefined}
                disabled={compactChoicesDisabled}
                onMouseEnter={prepareComposerOptionMarquee}
                onMouseLeave={clearComposerOptionMarquee}
                onFocus={prepareComposerOptionMarquee}
                onBlur={clearComposerOptionMarquee}
                onClick={() => {
                  if (activeStory) return selectStory(option);
                  if (submittingRef.current) return;
                  submittingRef.current = true;
                  try {
                    restoreCompactExportHistoryToBottomForOutgoingMessage();
                    if (candySession) {
                      answeredCandyRef.current = { session: candySession, options: candyOptions };
                      promptPressAtRef.current = Infinity;
                    }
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
            {seatReply && <SeatReplyHint copy={seatReply} onWrite={() => {
              if (compactChoicesDisabled || compactTextEntryLocked) return;
              if (effectiveCompactChatState === 'input') compactInputRef.current?.focus({ preventScroll: true });
              else requestCompactChatState('input');
            }} />}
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
      data-compact-has-visible-choices={compactChoiceLayerOpen ? 'true' : 'false'}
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
      data-yui15-step={practice?.s.step.stepId}
      data-chat-surface-mode={chatSurfaceMode}
      data-compact-chat-state={effectiveCompactChatState}
      data-theater-active={theaterActive ? 'true' : 'false'}
      data-compact-export-history-open={isCompactSurface && compactExportHistoryOpen ? 'true' : 'false'}
      data-compact-export-controls-open={isCompactSurface && compactExportControlsVisible ? 'true' : 'false'}
      data-compact-export-preview-open={isCompactSurface && history.panelProps.previewOpen ? 'true' : 'false'}
      data-compact-export-selected-count={isCompactSurface ? history.panelProps.selectedCount : 0}
      data-compact-export-auto-scroll={isCompactSurface && history.panelProps.autoScrollToBottom ? 'true' : 'false'}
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
      {isCompactSurface ? (
        <CompactInlineExportHistory
          key={practice ? 'practice' : 'ordinary'}
          history={history}
          resize={practice ? {} : historyResize}
          messages={messages}
          assistantName={assistantName}
          failedStatusLabel={failedStatusLabel}
          composerDisabled={composerDisabled || (!!practice && (!messages.length || practice.s.controls))}
          compactCollapsing={compactCollapsing}
          theaterPresentation={theaterPresentation}
          theaterReplyPending={theaterReplyPending}
          focusThinking={focusThinking}
          onMessageAction={onMessageAction}
          onTheaterEnd={onTheaterEnd}
        >
          {chatSurfaceMode === 'compact' && !theaterActive && !catLocalTextOnly ? (
            <CompactAskOrRecommendationPrompt messages={messages} onAction={onMessageAction} />
          ) : null}
        </CompactInlineExportHistory>
      ) : null}
      {compactMusicPlayerMountNode}
      {!practice && isCompactSurface && !catLocalTextOnly && !theaterActive && !compactCollapsing &&
        <LifeSurface messages={messages} openHistory={history.openCompactExportHistory}
          historyOpen={compactExportHistoryMounted && compactExportHistoryOpen && !history.panelProps.previewOpen} />}
      {compactChoiceLayerNode}
      {compactVisitLayerNode}
      <AvatarToolItemManager
        open={!practice && isCompactSurface && !catLocalTextOnly && avatarToolManagerOpen}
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
              if (!isExplicitPointerSubmit && enterCycle.isPending()) return;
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
                      <CompactComposerBar
                        key={practice ? practice.s.step.stepId : 'ordinary'}
                        enterCycle={enterCycle}
                        fixedDraft={!!practice && !practice.canType}
                        effectiveCompactChatState={effectiveCompactChatState}
                        compactInputRef={compactInputRef}
                        inputPlaceholder={seatReply?.placeholder ?? inputPlaceholder}
                        theaterFreeInputHint={theaterFreeInputHint}
                        visibleDraft={visibleDraft}
                        compactTextEntryLocked={compactTextEntryLocked}
                        composerDisabled={composerDisabled}
                        composerHidden={composerHidden}
                        capsuleLabel={compactSpeechHidesOldTurn ? compactEmptyStateText : compactPreviewText}
                        onChangeDraft={practice ? practice.setDraft : theaterActive ? setTheaterDraft : catLocalTextOnly ? setCatDraft : setDraft}
                        onEnterSubmit={(value, refocusCompactInput) => submitDraft(value, 'enter', { refocusCompactInput })}
                        requestCompactChatState={requestCompactChatState}
                        updateCompactInputScrollMask={updateCompactInputScrollMask}
                        onFocusChange={(focused) => {
                          setCompactInputFocused(focused);
                          if (focused ? compactKeyboardModality : compactSpeechKeyboardExpandRef.current) {
                            compactSpeechKeyboardExpandRef.current = focused;
                            setCompactSpeechExpandedState(focused, { quiet: true });
                          }
                        }}
                        scheduleCompactInputCollapse={scheduleCompactInputCollapse}
                      >
                        {compactMessagePreview?.isAssistant && !compactSuppressAssistantFallback && compactPreviewDisplayText
                          && !compactSpeechHidesOldTurn ? (
                          <ScreenObservationExposure messages={messages} turnId={compactMessagePreview.turnId}
                            onAction={onMessageAction} />
                        ) : null}
                      </CompactComposerBar>
                    </div>
                    {/* 点按毛线球收成小球，按住拖动整条。 */}
                    {/* Keep the animation's ball, icon and tail refs alive until unfold has cleared the shell. */}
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
                  <CompactMessageStream
                    caption={caption}
                    reveal={reveal}
                    sendFeedback={sendFeedback}
                    speech={speech}
                    compactSpeechRef={compactSpeechRef}
                    onActivate={() => {
                      if (compactTextEntryLocked || composerHidden) return;
                      if (effectiveCompactChatState === 'input') compactInputRef.current?.focus({ preventScroll: true });
                      else requestCompactChatState('input');
                    }}
                  />
                  {!catLocalTextOnly && !theaterActive ? (
                    <CompactToolDrawer
                      host={props}
                      practice={practice}
                      composerDisabled={composerDisabled}
                      translateEnabled={translateEnabled}
                      galgameModeEnabled={galgameModeEnabled}
                      galgameToggleButtonLabel={galgameToggleButtonLabel}
                      toolIconItems={toolIconItems}
                      avatarToolRuntime={avatarToolRuntime}
                      drawer={drawer}
                      placement={toolPlacement}
                      history={history}
                      compactInputRef={compactInputRef}
                      guardCompactPointerHard={guardCompactPointerHard}
                      setCompactSpeechExpandedState={setCompactSpeechExpandedState}
                      setAvatarToolManagerAnchorRect={setAvatarToolManagerAnchorRect}
                      setAvatarToolManagerOpen={setAvatarToolManagerOpen}
                    />
                  ) : null}
                </div>
              ) : null}
            </form>
          </footer>
        ) : null}
      </section>
    </main>
  );
}
