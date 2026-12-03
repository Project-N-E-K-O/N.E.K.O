import { useChatScreenVisibility } from './ChatScreenVisibility';
import { Fragment, memo, useCallback, useRef, useEffect, useMemo, useState, type ReactNode } from 'react';
import MessageBubble from './MessageBubble';
import ScreenObservationExposure, {
  indexScreenObservations,
  screenObservationAnchorIdsFromIndex,
} from './ScreenObservationExposure';
import ThinkingDots from './ThinkingDots';
import { i18n } from './i18n';
import { hasVisibleMessageContent, type ChatMessage, type MessageAction } from './message-schema';

const MAX_DISPLAY_MESSAGES = 50;

type MessageListProps = {
  messages: ChatMessage[];
  ariaLabel?: string;
  failedStatusLabel?: string;
  thinking?: boolean;
  onAction?: (message: ChatMessage, action: MessageAction) => void;
  footer?: ReactNode;
  footerKey?: string;
  /** Extra rows rendered right after a message (e.g. an answered invitation trace). */
  renderAfterMessage?: (message: ChatMessage) => ReactNode;
};

function shouldGroupWithPrevious(current: ChatMessage, previous?: ChatMessage) {
  if (!previous) return false;
  if (current.role !== previous.role) return false;
  if (current.author !== previous.author) return false;
  if (current.role === 'system') return false;
  if (typeof current.createdAt === 'number' && typeof previous.createdAt === 'number') {
    if (Math.abs(current.createdAt - previous.createdAt) > 30 * 1000) {
      return false;
    }
  }
  return true;
}

function MessageList({
  messages,
  ariaLabel = i18n('chat.messageListAriaLabel', 'Chat messages'),
  failedStatusLabel = i18n('chat.messageFailed', 'Failed'),
  thinking = false,
  onAction,
  footer,
  footerKey,
  renderAfterMessage,
}: MessageListProps) {
  const { isMessageHidden } = useChatScreenVisibility();
  const containerRef = useRef<HTMLDivElement>(null);
  const shouldScrollRef = useRef(true);
  const followTailRef = useRef<{ count: number; lastId: string } | null>(null);
  const programmaticScrollTargetRef = useRef<number | null>(null);
  const scrollbarTimerRef = useRef<number | null>(null);
  const scrollFrameRef = useRef<number | null>(null);
  const exposureCacheRef = useRef(new Map<string, {
    onAction: typeof onAction;
    turnId: string | undefined;
    signature: string;
    node: ReactNode;
  }>());
  const [scrollbarState, setScrollbarState] = useState({
    visible: false,
    top: 0,
    height: 0,
    scrollable: false,
  });

  const displayMessages = useMemo(() => {
    const visible: ChatMessage[] = [];
    for (let index = messages.length - 1; index >= 0 && visible.length < MAX_DISPLAY_MESSAGES; index -= 1) {
      const message = messages[index];
      if (!isMessageHidden(message) && hasVisibleMessageContent(message)) visible.push(message);
    }
    return visible.reverse();
  }, [messages, isMessageHidden]);

  // Index observations only for turns with a visible assistant bubble.
  const observationIndex = useMemo(() => {
    const visibleTurns = new Set<string>();
    for (const message of displayMessages) {
      if (message.role === 'assistant' && message.turnId) visibleTurns.add(message.turnId);
    }
    return indexScreenObservations(messages, visibleTurns);
  }, [displayMessages, messages]);

  const exposureAnchorIds = useMemo(
    () => screenObservationAnchorIdsFromIndex(displayMessages, observationIndex),
    [displayMessages, observationIndex],
  );

  // Reuse the same exposure element while its observations are unchanged, so
  // memoized bubbles keep a stable `exposure` prop across streamed tokens.
  const exposureByMessageId = useMemo(() => {
    const cache = exposureCacheRef.current;
    if (exposureAnchorIds.size === 0) {
      cache.clear();
      return null;
    }
    const exposures = new Map<string, ReactNode>();
    const liveIds = new Set<string>();
    for (const message of displayMessages) {
      if (!exposureAnchorIds.has(message.id)) continue;
      liveIds.add(message.id);
      const turnId = message.turnId;
      if (!turnId) continue;
      const signature = observationIndex.signatures.get(turnId) ?? '';
      const cached = cache.get(message.id);
      if (cached && cached.onAction === onAction && cached.turnId === turnId && cached.signature === signature) {
        exposures.set(message.id, cached.node);
        continue;
      }
      const observations = observationIndex.observationsByTurn.get(turnId);
      const node = <ScreenObservationExposure observations={observations} onAction={onAction} />;
      cache.set(message.id, { onAction, turnId, signature, node });
      exposures.set(message.id, node);
    }
    for (const id of cache.keys()) if (!liveIds.has(id)) cache.delete(id);
    return exposures;
  }, [displayMessages, exposureAnchorIds, observationIndex, onAction]);

  // Decides whether the list follows the tail. A reader who scrolled up keeps
  // their place while Neko streams, but a rebuilt list (history snapshot,
  // character switch) and the reader's own message bring the tail back.
  useEffect(() => {
    const lastMessage = displayMessages[displayMessages.length - 1];
    const previous = followTailRef.current;
    followTailRef.current = { count: displayMessages.length, lastId: lastMessage?.id ?? '' };

    if (!previous || displayMessages.length === 0) {
      shouldScrollRef.current = true;
      return;
    }
    if (lastMessage.id !== previous.lastId && previous.lastId) {
      // The old tail can be outside the rendered window after a large append.
      let appendedUserMessage = false;
      for (let index = messages.lastIndexOf(lastMessage); index >= 0; index -= 1) {
        const message = messages[index];
        if (message.id === previous.lastId) {
          if (appendedUserMessage) shouldScrollRef.current = true;
          return;
        }
        if (message.role === 'user' && !isMessageHidden(message) && hasVisibleMessageContent(message)) {
          appendedUserMessage = true;
        }
      }
    }
    // A rewritten history can have the same length as the previous window.
    if (displayMessages.length !== previous.count || lastMessage.id !== previous.lastId) {
      shouldScrollRef.current = true;
    }
  }, [displayMessages, isMessageHidden, messages]);

  const scheduleScrollToBottom = useCallback(() => {
    if (scrollFrameRef.current !== null) return;
    scrollFrameRef.current = window.requestAnimationFrame(() => {
      scrollFrameRef.current = null;
      const container = containerRef.current;
      if (!container || !shouldScrollRef.current) return;
      container.scrollTop = container.scrollHeight;
      // Record the offset the browser actually kept: the scroll event this
      // write produces can arrive after the content grew again, and must not be
      // mistaken for the reader leaving the tail.
      programmaticScrollTargetRef.current = container.scrollTop;
    });
  }, []);

  // Always instant scroll: behavior:'smooth' is silently broken in our Electron
  // host (window.scrollTo / element.scrollTo with behavior:'smooth' is a no-op),
  // which left the chat stuck at scrollTop=0 on mount and after each new message.
  // Coalesce writes into one animation frame so a burst of streaming updates
  // cannot force a synchronous layout per chunk.
  useEffect(() => {
    scheduleScrollToBottom();
  }, [displayMessages, thinking, footerKey, scheduleScrollToBottom]);

  const clearScrollbarTimer = useCallback(() => {
    if (scrollbarTimerRef.current === null) return;
    window.clearTimeout(scrollbarTimerRef.current);
    scrollbarTimerRef.current = null;
  }, []);

  // `show: 'keep'` recomputes the geometry without flipping visibility: a late
  // image load must not hide a scrollbar the user is currently dragging.
  const updateFloatingScrollbar = useCallback((show: boolean | 'keep') => {
    const container = containerRef.current;
    if (!container) return;
    const scrollableHeight = container.scrollHeight - container.clientHeight;
    if (scrollableHeight <= 1 || container.clientHeight <= 0 || container.scrollHeight <= 0) {
      clearScrollbarTimer();
      setScrollbarState(prev => (
        prev.scrollable || prev.visible
          ? { visible: false, top: 0, height: 0, scrollable: false }
          : prev
      ));
      return;
    }
    const height = Math.max(28, Math.round((container.clientHeight / container.scrollHeight) * container.clientHeight));
    const top = Math.round((container.scrollTop / scrollableHeight) * (container.clientHeight - height));
    setScrollbarState(prev => {
      const nextVisible = show === 'keep' ? prev.visible : show;
      if (
        prev.visible === nextVisible
        && prev.scrollable
        && prev.top === top
        && prev.height === height
      ) {
        return prev;
      }
      return { visible: nextVisible, top, height, scrollable: true };
    });
  }, [clearScrollbarTimer]);

  const revealFloatingScrollbar = useCallback(() => {
    updateFloatingScrollbar(true);
    clearScrollbarTimer();
    scrollbarTimerRef.current = window.setTimeout(() => {
      scrollbarTimerRef.current = null;
      updateFloatingScrollbar(false);
    }, 760);
  }, [clearScrollbarTimer, updateFloatingScrollbar]);

  // The observer is created once: observing the container (rather than a
  // snapshot of its children) still catches panel/size changes without
  // tearing down and rebuilding the observer on every streamed message.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const observer = new ResizeObserver(() => {
      scheduleScrollToBottom();
      updateFloatingScrollbar(false);
    });

    observer.observe(container);

    // Media inside a bubble can finish loading after the token that added it:
    // that grows the scroll height without resizing the container, so the
    // observer above would not fire. A capture listener catches those late
    // loads without re-observing every child on every streamed token.
    const handleMediaLoad = (event: Event) => {
      const target = event.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag !== 'IMG' && tag !== 'VIDEO' && tag !== 'CANVAS') return;
      scheduleScrollToBottom();
      updateFloatingScrollbar('keep');
    };
    // A collapsed card/details expanding is a child-only layout change too.
    const handleToggle = () => {
      scheduleScrollToBottom();
      updateFloatingScrollbar('keep');
    };
    container.addEventListener('load', handleMediaLoad, true);
    container.addEventListener('loadedmetadata', handleMediaLoad, true);
    container.addEventListener('toggle', handleToggle, true);

    return () => {
      observer.disconnect();
      container.removeEventListener('load', handleMediaLoad, true);
      container.removeEventListener('loadedmetadata', handleMediaLoad, true);
      container.removeEventListener('toggle', handleToggle, true);
    };
  }, [scheduleScrollToBottom, updateFloatingScrollbar]);

  // The container keeps its height while a bubble grows (marked-up text, a
  // <details> opening, an html card laying itself out), so a container-only
  // observer never fires for those. Observe the current tail node as well; the
  // effect re-runs when the tail changes, which is O(1) per appended message.
  const tailKey = displayMessages.length
    ? `${displayMessages[displayMessages.length - 1].id}:${footerKey ?? ''}:${thinking ? 1 : 0}`
    : `${footerKey ?? ''}:${thinking ? 1 : 0}`;
  useEffect(() => {
    const container = containerRef.current;
    const tail = container?.lastElementChild;
    if (!container || !tail) return;
    const observer = new ResizeObserver(() => {
      scheduleScrollToBottom();
      updateFloatingScrollbar('keep');
    });
    observer.observe(tail);
    return () => observer.disconnect();
  }, [tailKey, scheduleScrollToBottom, updateFloatingScrollbar]);

  useEffect(() => {
    updateFloatingScrollbar(false);
  }, [displayMessages, updateFloatingScrollbar]);

  useEffect(() => () => {
    clearScrollbarTimer();
    if (scrollFrameRef.current !== null) {
      window.cancelAnimationFrame(scrollFrameRef.current);
      scrollFrameRef.current = null;
    }
  }, [clearScrollbarTimer]);

  const handleScroll = () => {
    const container = containerRef.current;
    if (!container) return;

    const programmaticTarget = programmaticScrollTargetRef.current;
    if (programmaticTarget !== null) {
      programmaticScrollTargetRef.current = null;
      // Our own scroll-to-bottom, delivered late: keep following the tail even
      // if the content grew in between, otherwise the list stops short of the
      // newest message and never catches up.
      if (Math.abs(container.scrollTop - programmaticTarget) <= 2) {
        shouldScrollRef.current = true;
        revealFloatingScrollbar();
        return;
      }
    }

    const isNearBottom =
      container.scrollHeight - container.scrollTop - container.clientHeight < 60;
    shouldScrollRef.current = isNearBottom;
    revealFloatingScrollbar();
  };

  const scrollThumbStyle = {
    height: `${scrollbarState.height}px`,
    transform: `translateY(${scrollbarState.top}px)`,
  };

  if (displayMessages.length === 0 && !thinking && !footer) {
    return (
      <div className="message-list-shell" data-neko-capture-mask="history">
        <div className="message-list" ref={containerRef} aria-label={ariaLabel}>
        </div>
        {scrollbarState.scrollable ? (
          <div
            className="message-list-scroll-thumb"
            data-message-list-scrollbar-visible={scrollbarState.visible ? 'true' : undefined}
            style={scrollThumbStyle}
            aria-hidden="true"
          />
        ) : null}
      </div>
    );
  }

  return (
    <div className="message-list-shell" data-neko-capture-mask="history">
      <div className="message-list" ref={containerRef} aria-label={ariaLabel} onScroll={handleScroll}>
        {displayMessages.map((message, index) => (
          <Fragment key={message.id}>
            <MessageBubble
              message={message}
              isGroupedWithPrevious={shouldGroupWithPrevious(message, displayMessages[index - 1])}
              failedStatusLabel={failedStatusLabel}
              onAction={onAction}
              exposure={exposureByMessageId?.get(message.id)}
            />
            {renderAfterMessage?.(message)}
          </Fragment>
        ))}
        {footer}
        {thinking ? (
          <article className="message-row message-row-assistant focus-thinking-row" data-focus-thinking="true">
            <div className="avatar avatar-placeholder" aria-hidden="true" />
            <div className="message-stack">
              <div className="message-bubble message-bubble-assistant focus-thinking-bubble">
                <ThinkingDots />
              </div>
            </div>
          </article>
        ) : null}
      </div>
      {scrollbarState.scrollable ? (
        <div
          className="message-list-scroll-thumb"
          data-message-list-scrollbar-visible={scrollbarState.visible ? 'true' : undefined}
          style={scrollThumbStyle}
          aria-hidden="true"
        />
      ) : null}
    </div>
  );
}

export default memo(MessageList);
