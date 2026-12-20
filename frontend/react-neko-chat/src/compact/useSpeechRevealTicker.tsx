import { useState, useEffect, useMemo, useRef } from 'react';
import type { CaptionPause } from '../chat-store';
import type { CompactMessagePreview } from './message-preview';
import { type SpeechPlaybackState, useSpeechPlaybackSync } from './useSpeechPlaybackSync';

const COMPACT_SPEECH_REVEAL_MAX_CHARS_PER_SECOND = 8;
const COMPACT_SPEECH_FALLBACK_REVEAL_DELAY_MS = 700;
const NO_PAUSES: readonly CaptionPause[] = [];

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

// How many characters her voice speaks for this caption: the ones it shows and
// the ones it leaves out.
function getSpokenLength(text: string, pauses: readonly CaptionPause[]): number {
  return pauses.reduce((length, pause) => length + pause.spoken, text.length);
}

// How far the caption may go: while she reads out something it leaves out, the
// words that follow wait for her.
function getSpeechRevealLimit(text: string, pauses: readonly CaptionPause[], spokenSoFar: number): number {
  let spokenAt = spokenSoFar;
  for (const pause of pauses) {
    if (spokenAt < pause.at + pause.spoken) return pause.at;
    spokenAt -= pause.spoken;
  }
  return text.length;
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

// The audio ran dry but more of this turn's voice may follow (the next sentence
// is still being synthesized, the network stalled). Audio that names no turn is
// never followed by an end, so its stop counts as one.
function isSpeechPlaybackGap(state: SpeechPlaybackState | null, preview: { turnId?: string } | null): boolean {
  return isSpeechPlaybackStateForCompactPreview(state, preview)
    && !!(state.playbackTurnId || state.turnId)
    && !state.active
    && !state.ended;
}

type SpeechRevealTickerOptions = {
  isCompactSurface: boolean;
  compactMessagePreview: CompactMessagePreview | null;
  compactPreservedSpeechActive: boolean;
  compactPreviewText: string;
  compactPreviewIsStreaming: boolean;
};

export function useSpeechRevealTicker({
  isCompactSurface,
  compactMessagePreview,
  compactPreservedSpeechActive,
  compactPreviewText,
  compactPreviewIsStreaming,
}: SpeechRevealTickerOptions) {
  const { isCompactSurfaceRef, speechPlaybackStateRef, speechPlaybackState } = useSpeechPlaybackSync(isCompactSurface);
  const compactPreviewTextVisibleRef = useRef('');
  const previousCompactPreviewTextRef = useRef('');
  const compactSpeechVisibleLengthRef = useRef(0);
  const compactSpeechPlaybackStartedRef = useRef(false);
  const compactSpeechAnimationFrameRef = useRef<number | null>(null);
  const compactSpeechRevealCarryRef = useRef(0);
  const compactSpeechLastFrameTimeRef = useRef(0);
  // Identity of the turn the speech reveal is currently walking through (the
  // preview's turnStartId). Updated when the preview re-keys (messageId change),
  // so it holds the *previous* turn's anchor at the moment a new bubble arrives
  // — used to tell an appended bubble (same turn → keep revealing) from a
  // brand-new turn (rewind to the start) without text-prefix guessing.
  const compactSpeechRevealTurnIdRef = useRef('');
  // Bubble the reveal is in. The preview object is rebuilt on every streamed
  // chunk, so this is what tells "the same bubble got longer" from "a new
  // bubble joined the turn".
  const compactSpeechRevealMessageIdRef = useRef('');
  // Latest values for the fallback timer, which outlives the chunk that armed it.
  const compactMessagePreviewRef = useRef(compactMessagePreview);
  const compactPreviewTextLengthRef = useRef(compactPreviewText.length);
  const compactSpeechFallbackRevealRef = useRef(false);
  const compactSpeechFallbackTimerRef = useRef<number | null>(null);
  const [compactSpeechVisibleLength, setCompactSpeechVisibleLength] = useState(0);
  const [compactSpeechFallbackRevealActive, setCompactSpeechFallbackRevealActive] = useState(false);

  const compactMatchedSpeechPlaybackState = isSpeechPlaybackStateForCompactPreview(
    speechPlaybackState,
    compactMessagePreview,
  ) ? speechPlaybackState : null;
  const [compactPreviewTextVisible, setCompactPreviewTextVisible] = useState(
    compactPreviewIsStreaming ? '' : compactPreviewText,
  );
  const compactPreviewAllowsScroll = compactPreviewIsStreaming || !!compactMessagePreview?.isGuide;
  const compactPauses = compactMessagePreview?.pauses ?? NO_PAUSES;
  const compactSpokenLength = getSpokenLength(compactPreviewText, compactPauses);
  const compactPreviewSpeechDuration = useMemo(() => {
    if (!compactPreviewIsStreaming || !compactMatchedSpeechPlaybackState) {
      return null;
    }
    const audioDuration = compactMatchedSpeechPlaybackState.playbackEndAudioTime
      - compactMatchedSpeechPlaybackState.playbackStartAudioTime;
    if (!Number.isFinite(audioDuration) || audioDuration <= 0.05) {
      return null;
    }
    return getCompactSpeechRevealDuration(compactSpokenLength, audioDuration);
  }, [compactMatchedSpeechPlaybackState, compactPreviewIsStreaming, compactSpokenLength]);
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

  useEffect(() => {
    compactPreviewTextVisibleRef.current = compactPreviewTextVisible;
  }, [compactPreviewTextVisible]);

  useEffect(() => {
    compactSpeechVisibleLengthRef.current = compactSpeechVisibleLength;
  }, [compactSpeechVisibleLength]);

  useEffect(() => {
    if (!compactMessagePreview && compactPreservedSpeechActive) {
      return;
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
    const nextRevealMessageId = compactPreviewIsStreaming ? (compactMessagePreview?.messageId || '') : '';
    const continuesSameBubble = continuesPreviousTurn
      && nextRevealMessageId === compactSpeechRevealMessageIdRef.current;
    compactSpeechRevealMessageIdRef.current = nextRevealMessageId;

    const playbackState = speechPlaybackStateRef.current;
    const playbackActive = !!playbackState?.active
      && isSpeechPlaybackStateForCompactPreview(playbackState, compactMessagePreview);
    const playbackGap = isSpeechPlaybackGap(playbackState, compactMessagePreview);
    // The voice may have ended without a frame in between: what had arrived
    // by then is still shown at once, only the text after it is paced.
    const voiceJustFinished = continuesPreviousTurn
      && !playbackActive
      && !playbackGap
      && compactSpeechPlaybackStartedRef.current;
    const seedVisibleLength = continuesPreviousTurn
      ? Math.min(compactPreviewText.length, Math.max(
        compactSpeechVisibleLengthRef.current,
        voiceJustFinished ? compactPreviewTextLengthRef.current : 0,
      ))
      : 0;

    if (continuesSameBubble) {
      // The bubble only got longer (or settled). Model output arrives every few
      // dozen milliseconds while one character takes 125ms, so anything reset
      // here would never get far enough to show a character: keep the pace, the
      // partial character and the pending fallback timer as they are.
      if (seedVisibleLength !== compactSpeechVisibleLengthRef.current) {
        compactSpeechVisibleLengthRef.current = seedVisibleLength;
        setCompactSpeechVisibleLength(seedVisibleLength);
      }
      if (voiceJustFinished) {
        compactSpeechRevealCarryRef.current = 0;
        compactSpeechLastFrameTimeRef.current = 0;
      }
      // Text that arrives after the voice has ended walks on by itself; the
      // finished playback must not snap it to full. Before anything has been
      // shown, the bubble is still waiting for its voice or the fallback timer.
      // A voice in a gap still counts as started: its end finishes the caption.
      if (
        !playbackActive
        && !(playbackGap && compactSpeechPlaybackStartedRef.current)
        && (compactSpeechPlaybackStartedRef.current || seedVisibleLength > 0)
        && seedVisibleLength < compactPreviewText.length
      ) {
        compactSpeechPlaybackStartedRef.current = false;
        compactSpeechFallbackRevealRef.current = true;
        setCompactSpeechFallbackRevealActive(true);
      }
      return;
    }

    // When the same turn continues, keep or immediately start the fallback
    // reveal driver so appended text continues without a 700ms idle gap. The
    // playback state is still reset to false so a finished bubble's audio can't
    // snap the appended text to full; a voice that is only in a gap goes on.
    const sameTurnHasAppendedText = continuesPreviousTurn
      && seedVisibleLength < compactPreviewText.length;
    const keepFallbackReveal = continuesPreviousTurn && (
      compactSpeechFallbackRevealRef.current
      || sameTurnHasAppendedText
    );
    compactSpeechRevealTurnIdRef.current = nextRevealTurnId;

    compactSpeechVisibleLengthRef.current = seedVisibleLength;
    compactSpeechPlaybackStartedRef.current = continuesPreviousTurn
      && playbackGap
      && compactSpeechPlaybackStartedRef.current;
    compactSpeechFallbackRevealRef.current = keepFallbackReveal;
    compactSpeechRevealCarryRef.current = 0;
    compactSpeechLastFrameTimeRef.current = 0;
    setCompactSpeechVisibleLength(seedVisibleLength);
    setCompactSpeechFallbackRevealActive(keepFallbackReveal);
  }, [
    compactMessagePreview,
    compactMessagePreview?.messageId,
    compactPreservedSpeechActive,
    compactPreviewIsStreaming,
  ]);

  // After the effect above: it still needs the length from before this update.
  useEffect(() => {
    compactMessagePreviewRef.current = compactMessagePreview;
    compactPreviewTextLengthRef.current = compactPreviewText.length;
  }, [compactMessagePreview, compactPreviewText.length]);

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

  const compactPreviewHasText = compactPreviewText.length > 0;
  useEffect(() => {
    if (compactSpeechFallbackTimerRef.current !== null) {
      window.clearTimeout(compactSpeechFallbackTimerRef.current);
      compactSpeechFallbackTimerRef.current = null;
    }
    if (!compactPreviewIsStreaming || !compactPreviewHasText) {
      return undefined;
    }

    // Counted from the bubble's first text: re-arming on every chunk would hold
    // the caption back until the model has finished writing.
    compactSpeechFallbackTimerRef.current = window.setTimeout(() => {
      compactSpeechFallbackTimerRef.current = null;
      const playbackState = speechPlaybackStateRef.current;
      const playbackMatchesPreview = isSpeechPlaybackStateForCompactPreview(
        playbackState,
        compactMessagePreviewRef.current,
      );
      const textLength = compactPreviewTextLengthRef.current;
      const playbackHasStarted = !!playbackState?.active
        && playbackMatchesPreview
        && getEstimatedSpeechAudioTime(playbackState) >= playbackState.playbackStartAudioTime;
      if (playbackHasStarted) {
        // This timer will not fire again. A hidden window gets no frames, so the
        // voice could end before anything else notes that it had started, and
        // the caption would wait for it forever.
        compactSpeechPlaybackStartedRef.current = true;
      }
      // Runs while the chat is folded into the yarn ball too: the timer fires
      // once per bubble, and unfolding mid-sentence must find the caption where
      // she is, not waiting at the start.
      if (
        compactSpeechPlaybackStartedRef.current
        // Bail when the reveal is already being driven or has finished — NOT
        // merely when visibleLength > 0. A same-turn continuation seeds a
        // nonzero prefix that may still be stalled (e.g. the previous bubble was
        // revealed by speech, the appended bubble gets no playback/unavailable
        // signal); the old `> 0` guard left that frozen. Let the timer engage so
        // it reveals the appended text instead.
        || compactSpeechFallbackRevealRef.current
        || compactSpeechVisibleLengthRef.current >= textLength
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
        Math.min(1, textLength),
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
  }, [
    compactMessagePreview?.messageId,
    compactMessagePreview?.turnStartId,
    compactPreviewHasText,
    compactPreviewIsStreaming,
  ]);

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

    if (!compactPreviewIsStreaming) {
      return;
    }

    // This effect restarts on every streamed chunk, so it must not touch the
    // partial character or the last frame time. The clock is stopped instead
    // whenever there is nothing to walk, so a pause is not counted as progress.
    const stopRevealClock = () => {
      compactSpeechRevealCarryRef.current = 0;
      compactSpeechLastFrameTimeRef.current = 0;
    };

    const tick = (frameTime: number) => {
      const playbackState = isSpeechPlaybackStateForCompactPreview(
        speechPlaybackStateRef.current,
        compactMessagePreview,
      ) ? speechPlaybackStateRef.current : null;
      // In a gap the caption walks on by itself until the voice resumes or ends:
      // showing the rest at once would put it a whole reply ahead of her.
      const playbackGap = isSpeechPlaybackGap(playbackState, compactMessagePreview);
      const fallbackReveal = compactSpeechFallbackRevealRef.current;
      const shouldContinueAfterSpeech = (compactSpeechPlaybackStartedRef.current || fallbackReveal)
        && compactSpeechVisibleLengthRef.current < compactPreviewText.length;
      if (!playbackState?.active && !playbackGap && compactSpeechPlaybackStartedRef.current) {
        if (compactSpeechVisibleLengthRef.current < compactPreviewText.length) {
          compactSpeechVisibleLengthRef.current = compactPreviewText.length;
          setCompactSpeechVisibleLength(compactPreviewText.length);
        }
        stopRevealClock();
        compactSpeechAnimationFrameRef.current = null;
        return;
      }
      if (!playbackState?.active && !shouldContinueAfterSpeech) {
        stopRevealClock();
        // Text is still waiting for its voice or the fallback timer: keep
        // looking, the voice may start without re-rendering (folded chat).
        compactSpeechAnimationFrameRef.current = compactSpeechVisibleLengthRef.current < compactPreviewText.length
          ? window.requestAnimationFrame(tick)
          : null;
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
        stopRevealClock();
        compactSpeechAnimationFrameRef.current = window.requestAnimationFrame(tick);
        return;
      }
      if (speechHasStarted) {
        compactSpeechPlaybackStartedRef.current = true;
        // The voice leads from here, so its end finishes the caption. While the
        // chat is folded this is the only place that notices it has started.
        if (fallbackReveal) {
          compactSpeechFallbackRevealRef.current = false;
          setCompactSpeechFallbackRevealActive(false);
        }
      }

      if (compactSpeechLastFrameTimeRef.current <= 0) {
        compactSpeechLastFrameTimeRef.current = frameTime;
      }
      const deltaSeconds = Math.max(0, (frameTime - compactSpeechLastFrameTimeRef.current) / 1000);
      compactSpeechLastFrameTimeRef.current = frameTime;

      const followsVoice = !!playbackState?.active && audioDuration > 0.05;
      const charsPerSecond = followsVoice
        ? compactSpokenLength / getCompactSpeechRevealDuration(compactSpokenLength, audioDuration)
        : COMPACT_SPEECH_REVEAL_MAX_CHARS_PER_SECOND;
      // Only the audio that has arrived is scheduled: early in a long reply its
      // end makes her seem much further on than she is, and it may run dry in the
      // middle of a table. What is left out takes at least the time its
      // characters need, counted on through a gap so that a lost end cannot
      // hold the caption for good.
      let spokenSoFar = Infinity;
      if (playbackState && compactSpeechPlaybackStartedRef.current && (followsVoice || playbackGap)) {
        const elapsed = getEstimatedSpeechAudioTime({ ...playbackState, active: true })
          - playbackState.playbackStartAudioTime;
        spokenSoFar = elapsed * COMPACT_SPEECH_REVEAL_MAX_CHARS_PER_SECOND;
        if (followsVoice) spokenSoFar = Math.min(spokenSoFar, compactSpokenLength * elapsed / audioDuration);
      }
      const revealLimit = getSpeechRevealLimit(compactPreviewText, compactPauses, spokenSoFar);
      if (compactSpeechVisibleLengthRef.current >= revealLimit) {
        stopRevealClock();
        compactSpeechAnimationFrameRef.current = window.requestAnimationFrame(tick);
        return;
      }
      compactSpeechRevealCarryRef.current += charsPerSecond * deltaSeconds;
      const step = Math.floor(compactSpeechRevealCarryRef.current);
      if (step > 0) {
        compactSpeechRevealCarryRef.current -= step;
        const nextLength = Math.min(revealLimit, compactSpeechVisibleLengthRef.current + step);
        if (nextLength > compactSpeechVisibleLengthRef.current) {
          compactSpeechVisibleLengthRef.current = nextLength;
          setCompactSpeechVisibleLength(nextLength);
        }
      }
      // Everything is shown while the voice goes on: later text starts its own
      // count instead of spending the time spent waiting for it.
      if (compactSpeechVisibleLengthRef.current >= compactPreviewText.length) {
        stopRevealClock();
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

  return {
    compactSpeechVisibleLength,
    compactPreviewAllowsScroll,
    compactPreviewDisplayText,
    compactPreviewDisplayContent,
  };
}

export type SpeechRevealTicker = ReturnType<typeof useSpeechRevealTicker>;
