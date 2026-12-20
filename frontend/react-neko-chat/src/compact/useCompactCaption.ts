import { useState, useEffect, useMemo, useRef } from 'react';
import { getChatCompanionEmptyStateFallback, getChatEmptyStateFallback } from './chat-copy';
import { i18n } from '../i18n';
import {
  applyChatCaptionUpdate,
  captionPauses,
  type ChatCaptionSlice,
  type ChatTurnLifecycleSlice,
} from '../chat-store';
import type { ChatMessage } from '../message-schema';
import {
  type CompactMessagePreview,
  normalizeCompactPreviewText,
  getCompactMessagePreview,
} from './message-preview';

type CompactCaptionOptions = {
  storeCaption: Readonly<ChatCaptionSlice> | null;
  storeTurnLifecycle: Readonly<ChatTurnLifecycleSlice> | null;
  captionManagedByStore: boolean;
  messages: ChatMessage[];
  composerHidden: boolean;
  goodbyeComposerHidden: boolean;
  hiddenMessageIds: ReadonlySet<string>;
  isMessageHidden: (message: ChatMessage) => boolean;
  theaterActive: boolean;
  guideChatButtonsLocked: boolean;
  theaterFreeInputHint: string;
};

export function useCompactCaption({
  storeCaption,
  storeTurnLifecycle,
  captionManagedByStore,
  messages,
  composerHidden,
  goodbyeComposerHidden,
  hiddenMessageIds,
  isMessageHidden,
  theaterActive,
  guideChatButtonsLocked,
  theaterFreeInputHint,
}: CompactCaptionOptions) {
  const compactSpeechPreviewIdRef = useRef('');
  const compactSpeechPreviewTextRef = useRef('');
  const compactSpeechPreviewTurnIdRef = useRef('');
  const activeCompactGameSessionIdRef = useRef('');
  const compactAssistantTurnGameSessionIdRef = useRef('');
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
      pauses: captionPauses(compactCaptionState.segments),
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
        pauses: Array.isArray(detail?.pauses) ? detail.pauses : undefined,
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

  return {
    compactCaptionState,
    compactAssistantStreamingGap,
    compactMessagePreview,
    compactSuppressAssistantFallback,
    compactPreservedSpeechActive,
    compactEmptyStateText,
    compactPreviewText,
    compactPreviewIsStreaming,
  };
}

export type CompactCaption = ReturnType<typeof useCompactCaption>;
