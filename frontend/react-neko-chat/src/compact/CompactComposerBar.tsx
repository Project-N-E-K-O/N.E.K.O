import { useRef, type ReactNode } from 'react';
import type { CompactChatState } from '../message-schema';
import { hasSingleInsertedLineBreak } from './state-helpers';

// The form stays mounted while the capsule and textarea swap. Keep the Enter
// cycle in the parent so implicit WebKit submits see the same IME state.
export function useCompactEnterCycle() {
  const composerIsComposingRef = useRef(false);
  const composerImeCommitPendingRef = useRef(false);
  const composerEnterCycleActiveRef = useRef(false);
  const composerEnterCycleImeRef = useRef(false);
  const composerEnterCycleShiftRef = useRef(false);
  const composerEnterCycleLineBreakRef = useRef(false);
  const composerEnterCycleDraftRef = useRef('');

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

  function isPending() {
    return composerEnterCycleActiveRef.current
      || composerIsComposingRef.current
      || composerImeCommitPendingRef.current;
  }

  return {
    composerIsComposingRef,
    composerImeCommitPendingRef,
    composerEnterCycleActiveRef,
    composerEnterCycleImeRef,
    composerEnterCycleShiftRef,
    composerEnterCycleLineBreakRef,
    composerEnterCycleDraftRef,
    completeComposerEnterCycle,
    isPending,
  };
}

type CompactComposerBarProps = {
  enterCycle: ReturnType<typeof useCompactEnterCycle>;
  effectiveCompactChatState: CompactChatState;
  compactInputRef: React.RefObject<HTMLTextAreaElement>;
  inputPlaceholder: string;
  theaterFreeInputHint: string;
  visibleDraft: string;
  compactTextEntryLocked: boolean;
  fixedDraft?: boolean;
  composerDisabled: boolean;
  composerHidden: boolean;
  capsuleLabel: string;
  onChangeDraft: (draft: string) => void;
  onEnterSubmit: (draft: string | undefined, refocus: boolean) => void;
  requestCompactChatState: (state: CompactChatState) => void;
  updateCompactInputScrollMask: () => void;
  onFocusChange: (focused: boolean) => void;
  scheduleCompactInputCollapse: () => void;
  children: ReactNode;
};

export function CompactComposerBar({
  enterCycle,
  effectiveCompactChatState,
  compactInputRef,
  inputPlaceholder,
  theaterFreeInputHint,
  visibleDraft,
  compactTextEntryLocked,
  fixedDraft = false,
  composerDisabled,
  composerHidden,
  capsuleLabel,
  onChangeDraft,
  onEnterSubmit,
  requestCompactChatState,
  updateCompactInputScrollMask,
  onFocusChange,
  scheduleCompactInputCollapse,
  children,
}: CompactComposerBarProps) {
  const {
    composerIsComposingRef,
    composerImeCommitPendingRef,
    composerEnterCycleActiveRef,
    composerEnterCycleImeRef,
    composerEnterCycleShiftRef,
    composerEnterCycleLineBreakRef,
    composerEnterCycleDraftRef,
    completeComposerEnterCycle,
  } = enterCycle;

  if (effectiveCompactChatState !== 'input') {
    // The visible text can float above the surface. The transparent button stays in place.
    return (
      <button
        className="compact-chat-capsule-button"
        type="button"
        data-compact-hit-region="true"
        data-compact-hit-region-id="capsule:text"
        data-compact-hit-region-kind="capsule-text"
        aria-label={capsuleLabel || inputPlaceholder}
        disabled={compactTextEntryLocked}
        onClick={() => {
          if (composerHidden) return;
          if (compactTextEntryLocked) return;
          requestCompactChatState('input');
        }}
      >
        {children}
      </button>
    );
  }

  return (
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
      readOnly={compactTextEntryLocked || fixedDraft}
      disabled={composerDisabled}
      onScroll={updateCompactInputScrollMask}
      onFocus={() => onFocusChange(true)}
      onChange={(event) => {
        if (!compactTextEntryLocked) onChangeDraft(event.target.value);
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

        if (shouldRestoreDraft) onChangeDraft(draftBeforeEnter);
        if (shouldSubmit) {
          event.preventDefault();
          onEnterSubmit(shouldRestoreDraft ? draftBeforeEnter : undefined, true);
        }
      }}
      onPointerUp={() => {
        if (!composerIsComposingRef.current
          && !composerEnterCycleActiveRef.current) {
          composerImeCommitPendingRef.current = false;
        }
      }}
      onBlur={() => {
        onFocusChange(false);
        const {
          draftBeforeEnter,
          shouldRestoreDraft,
          shouldSubmit,
        } = completeComposerEnterCycle();
        composerIsComposingRef.current = false;
        composerImeCommitPendingRef.current = false;

        if (shouldRestoreDraft) onChangeDraft(draftBeforeEnter);
        if (shouldSubmit) onEnterSubmit(draftBeforeEnter, false);
        scheduleCompactInputCollapse();
      }}
    />
  );
}
