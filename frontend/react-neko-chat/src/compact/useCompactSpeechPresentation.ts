import { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import type { CompactPointerGuard } from './compactPointerGuard';
import {
  COMPACT_SPEECH_MAX_ROWS,
  COMPACT_SURFACE_LINE_HEIGHT,
  getNextCompactSpeechPosition,
  type CompactSpeechPosition,
} from './layout/compactSurfaceLayout';
import type { CompactCaption } from './useCompactCaption';
import type { SpeechRevealTicker } from './useSpeechRevealTicker';
import type { useCompactSurfaceResize } from './layout/useCompactSurfaceResize';
import type { CompactSendFeedback } from './useCompactSendFeedback';

// 她说完以后，上沿那行小字再留 3 秒
const COMPACT_SPEECH_TICKER_LINGER_MS = 3000;
// 鼠标停在她那一行上多久展开全文、移开多久收回
const COMPACT_SPEECH_EXPAND_DELAY_MS = 250;
const COMPACT_SPEECH_COLLAPSE_DELAY_MS = 300;
const COMPACT_SPEECH_LONG_PRESS_MS = 450;

// 文字和外框的高度过渡可能单独运行。附件向下展开时，外框高度还要扣除 --compact-down。
function pauseSpeechHeightTransitions(speech: HTMLElement) {
  const runningTransitions = (node: Element | null, ...properties: string[]) => (node?.getAnimations?.() ?? []).filter(
    animation => animation.playState === 'running'
      && 'transitionProperty' in animation
      && typeof animation.transitionProperty === 'string'
      && properties.includes(animation.transitionProperty),
  );
  const heights = [
    ...runningTransitions(speech, 'height'),
    ...runningTransitions(speech.closest('.compact-chat-surface-shell'), '--compact-frame-h', '--compact-down'),
  ];
  if (!heights.length) return;
  for (const animation of heights) {
    // pause() 到下一帧才生效，回写当前进度，避免比宿主刚量到的高度多走一帧。
    const time = animation.currentTime;
    animation.pause();
    if (time !== null) animation.currentTime = time;
  }
  return () => {
    for (const animation of heights) {
      if (animation.playState === 'paused') animation.play();
    }
  };
}

type CompactSpeechPresentationOptions = {
  caption: CompactCaption;
  reveal: SpeechRevealTicker;
  sendFeedback: CompactSendFeedback;
  isCompactSurface: boolean;
  compactUserTyping: boolean;
  compactSpeechBlocked: boolean;
  compactInputFocused: boolean;
  compactToolbarEditing: boolean;
  compactSpeechRef: React.RefObject<HTMLDivElement>;
  compactContentHiddenRef: React.RefObject<boolean>;
  compactPointerGuardRef: React.RefObject<CompactPointerGuard>;
  compactToolOriginDragRef: React.RefObject<{ moved: boolean; pointerType: string }>;
  compactSurfaceResizeStateRef: ReturnType<typeof useCompactSurfaceResize>['compactSurfaceResizeStateRef'];
  guardCompactPointerSoft: () => void;
};

export function useCompactSpeechPresentation({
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
}: CompactSpeechPresentationOptions) {
  const { compactMessagePreview, compactPreviewText, compactEmptyStateText, compactPreviewIsStreaming } = caption;
  const { compactSpeechVisibleLength } = reveal;
  const { compactAwaitingReply, compactSpeechHidesOldTurn, compactAfterSend, compactSpeechDots } = sendFeedback;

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
  // A draft can replace a line in the same render that moves it into history.
  // Only linger while there is still a line to show above the composer.
  const compactSpeechHasContent = compactSpeechDots ||
    !!(compactSpeechHidesOldTurn ? compactEmptyStateText : reveal.compactPreviewDisplayText).trim();
  const compactSpeechLive = compactSpeechSpeaking || (compactSpeechLingering && compactSpeechHasContent);
  const compactSpeechShowsEmptyState = !compactSpeechDots && (compactSpeechHidesOldTurn
    ? !!compactEmptyStateText
    : (!!compactPreviewText
      && compactPreviewText === compactEmptyStateText
      && !compactMessagePreview?.text));
  const [compactSpeechExpanded, setCompactSpeechExpanded] = useState(false);
  const [compactSpeechWrapHeight, setCompactSpeechWrapHeight] = useState(0);
  const compactSpeechRows = Math.max(1, Math.round(compactSpeechWrapHeight / COMPACT_SURFACE_LINE_HEIGHT));
  const compactSpeechOverflowing = compactSpeechWrapHeight > COMPACT_SURFACE_LINE_HEIGHT + 1;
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

  const measureSpeechHeight = useCallback(() => {
    const wrap = compactSpeechRef.current?.querySelector<HTMLElement>('.compact-chat-speech-wrap');
    if (wrap) setCompactSpeechWrapHeight(wrap.offsetHeight);
  }, [compactSpeechRef]);

  // 量她的话：一行放不放得下（放不下才能展开看全文）、折行有几行、句尾要往左挪多少
  const measureSpeech = () => {
    const node = compactSpeechRef.current;
    if (!isCompactSurface || !node) return;
    const line = node.querySelector<HTMLElement>('.compact-chat-capsule-text');
    const view = node.querySelector<HTMLElement>('.compact-chat-speech-view');
    if (!line || !view) return;
    // 拖动时流式文字继续更新和滚动，松手再量行数，避免折行触发新的高度过渡。
    if (!compactSpeechExpanded || !compactToolOriginDragRef.current?.moved) measureSpeechHeight();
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
  };
  useLayoutEffect(measureSpeech);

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
    let pendingRelease: { pointerId: number; expiresAt: number } | null = null;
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
    const scheduleCollapse = () => {
      if (!compactSpeechExpandedRef.current || leaveTimer || compactSpeechKeyboardExpandRef.current) return;
      leaveTimer = window.setTimeout(() => {
        leaveTimer = 0;
        if (lastPoint && compactSpeechZoneRef.current(lastPoint.x, lastPoint.y)) return;
        setCompactSpeechExpandedState(false);
      }, COMPACT_SPEECH_COLLAPSE_DELAY_MS);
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
      scheduleCollapse();
    };
    // 触屏：长按展开，点别处收回
    let longPressTimer = 0;
    const handlePointerDown = (event: PointerEvent) => {
      pendingRelease = null;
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
    const handlePointerUp = (event: PointerEvent) => {
      cancelLongPress();
      // 经过文字会取消收回计时器，但在桌面壳松手后的短时间内仍要认同一指针的实际落点。
      if (!pendingRelease || pendingRelease.pointerId !== event.pointerId) return;
      const { expiresAt } = pendingRelease;
      pendingRelease = null;
      if (performance.now() >= expiresAt) return;
      lastPoint = { x: event.clientX, y: event.clientY };
      scheduleCollapse();
    };
    const clearTimers = () => {
      clearEnter();
      clearLeave();
      cancelLongPress();
    };
    // 从文字移到毛线球时可能已经排了收回。拖动途中改变条高会让历史区的锚点跳动。
    let resumeHeights: (() => void) | undefined;
    const handleDragGrab = () => {
      if (!compactToolOriginDragRef.current?.moved) return;
      clearTimers();
      const speech = compactSpeechRef.current;
      if (speech && compactSpeechPositionRef.current === 'inline') {
        resumeHeights = pauseSpeechHeightTransitions(speech);
      }
    };
    const handleDragEnd = (event: Event) => {
      const drag = compactToolOriginDragRef.current;
      if (!drag?.moved) return;
      resumeHeights?.();
      resumeHeights = undefined;
      if (compactSpeechExpandedRef.current) measureSpeechHeight();
      // 触屏长按展开后，等下次点在文字外面再收回。
      if (drag.pointerType === 'touch') return;
      // 松手后未必还有 pointermove，用落点和移动后的文字区域重新判断。
      const detail = (event as CustomEvent<{ reason: string; pointerId: number; clientX: number; clientY: number }>).detail;
      const desktopRelease = detail?.reason === 'desktop-release';
      const released = desktopRelease || detail?.reason === 'pointerup' || detail?.reason === 'buttons-release';
      lastPoint = released ? { x: detail.clientX, y: detail.clientY } : null;
      scheduleCollapse();
      if (desktopRelease && leaveTimer) {
        pendingRelease = { pointerId: detail.pointerId, expiresAt: performance.now() + COMPACT_SPEECH_COLLAPSE_DELAY_MS };
      }
    };
    window.addEventListener('neko:compact-surface-drag-grab', handleDragGrab);
    window.addEventListener('neko:compact-surface-drag-end', handleDragEnd);
    document.addEventListener('pointermove', handleMove, true);
    document.addEventListener('pointerdown', handlePointerDown, true);
    document.addEventListener('pointerup', handlePointerUp, true);
    document.addEventListener('pointercancel', cancelLongPress, true);
    return () => {
      clearTimers();
      resumeHeights?.();
      window.removeEventListener('neko:compact-surface-drag-grab', handleDragGrab);
      window.removeEventListener('neko:compact-surface-drag-end', handleDragEnd);
      document.removeEventListener('pointermove', handleMove, true);
      document.removeEventListener('pointerdown', handlePointerDown, true);
      document.removeEventListener('pointerup', handlePointerUp, true);
      document.removeEventListener('pointercancel', cancelLongPress, true);
    };
  }, [isCompactSurface, measureSpeechHeight, setCompactSpeechExpandedState]);

  // 她的话：和你的话共用中间那一行。同一个元素在条里、上沿外面的小字之间连续地移动、缩小；
  // 放不下时鼠标停一会儿往上长成全文。它不接点击（点这一行是下面那颗透明的「点进去打字」），只有展开着、或者是上沿的小字时接鼠标。
  const compactSpeechTickerInteractive = compactSpeechHasContent && compactSpeechPosition === 'ticker' && compactSpeechOverflowing;
  // 她那一行变成能点 / 展开（带上几何标记），或者不再能点：宿主上报的可点范围要加上或去掉它
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const frameId = window.requestAnimationFrame(() => {
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    });
    return () => window.cancelAnimationFrame(frameId);
  }, [compactSpeechExpanded, compactSpeechTickerInteractive, isCompactSurface]);

  return {
    measureSpeech,
    compactSpeechHasContent,
    compactSpeechExpanded,
    compactSpeechPosition,
    compactSpeechPositionRef,
    compactSpeechTone,
    compactSpeechView,
    compactSpeechShownRows,
    compactSpeechKeyboardExpandRef,
    setCompactSpeechExpandedState,
    compactSpeechZoneRef,
    compactSpeechTickerInteractive,
  };
}

export type CompactSpeechPresentation = ReturnType<typeof useCompactSpeechPresentation>;
