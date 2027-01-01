import type { CompactCaption } from './useCompactCaption';
import type { SpeechRevealTicker } from './useSpeechRevealTicker';
import type { CompactSendFeedback } from './useCompactSendFeedback';
import type { CompactSpeechPresentation } from './useCompactSpeechPresentation';

type CompactMessageStreamProps = {
  caption: CompactCaption;
  reveal: SpeechRevealTicker;
  sendFeedback: CompactSendFeedback;
  speech: CompactSpeechPresentation;
  compactSpeechRef: React.RefObject<HTMLDivElement>;
  onActivate: () => void;
};

export function CompactMessageStream({
  caption,
  reveal,
  sendFeedback,
  speech,
  compactSpeechRef,
  onActivate,
}: CompactMessageStreamProps) {
  const { compactMessagePreview, compactPreviewIsStreaming, compactEmptyStateText } = caption;
  const { compactPreviewDisplayText, compactPreviewDisplayContent, compactPreviewAllowsScroll } = reveal;
  const { compactSpeechHidesOldTurn, compactSpeechDots } = sendFeedback;
  const {
    compactSpeechExpanded,
    compactSpeechPosition,
    compactSpeechPositionRef,
    compactSpeechTone,
    compactSpeechView,
    compactSpeechKeyboardExpandRef,
    setCompactSpeechExpandedState,
    compactSpeechTickerInteractive,
  } = speech;

  return (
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
      onTransitionEnd={event => {
        // The send button can finish moving after the final render of a line.
        if (event.target === event.currentTarget && event.propertyName === 'max-width') speech.measureSpeech();
      }}
      onMouseDown={(event) => {
        // 展开着的时候点一下仍然是「点进去打字」
        if (compactSpeechPositionRef.current !== 'inline') return;
        event.preventDefault();
        onActivate();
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
      <span className="compact-chat-speech-label" hidden={!speech.compactSpeechHasContent} aria-hidden="true" />
      <span className="compact-chat-speech-view">
        <span className="compact-chat-speech-line">
          <span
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
  );
}
