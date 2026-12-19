import { useCallback, useEffect, useRef, useSyncExternalStore } from 'react';
import { CONVERSATION_RESET_EVENTS, isConversationResetEvent, useChatScreenVisibility } from '../ChatScreenVisibility';
import { hasVisibleMessageContent, type ChatMessage, type ChoiceOption, type ChoicePrompt } from '../../message-schema';

// In-memory record of mini-game invitations the user answered in this window.
// The host clears the choice prompt as soon as a choice is sent, so the chat
// keeps this record to leave a one-line trace ("✓ Play") under the message the
// invitation followed. Nothing here is persisted: the decision itself is still
// owned and stored by the host/backend.
export type MiniGameInviteResolution = {
  sessionId: string;
  choice: string;
  gameType: string;
  /** Option label sent by the backend; fallback when no localized label exists. */
  label: string;
  /** Visible message the invitation was shown after. */
  anchorMessageId: string;
  /** Prompt snapshot, used to play the collapse animation from the full card. */
  prompt: NonNullable<ChoicePrompt>;
  /** True once the collapse animation has played (or must not play). */
  settled: boolean;
};

const MAX_RESOLUTIONS = 20;
let resolutions: readonly MiniGameInviteResolution[] = [];
const listeners = new Set<() => void>();

function emit(next: readonly MiniGameInviteResolution[]) {
  resolutions = next;
  listeners.forEach(listener => listener());
}

// A new conversation (character switch, cleared history) takes its traces with
// it, using the same reset rule as the cleared-screen state.
let resetListenerInstalled = false;
function installConversationResetListener() {
  if (resetListenerInstalled || typeof window === 'undefined') return;
  resetListenerInstalled = true;
  const reset = (event: Event) => {
    if (isConversationResetEvent(event) && resolutions.length > 0) emit([]);
  };
  CONVERSATION_RESET_EVENTS.forEach(name => window.addEventListener(name, reset));
}

function subscribe(listener: () => void) {
  installConversationResetListener();
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function getSnapshot() {
  return resolutions;
}

// A fresh record is provisional until the host is seen to have taken the
// choice, so it must not evict older traces; the cap is applied on confirm.
export function recordMiniGameInviteResolution(resolution: MiniGameInviteResolution) {
  if (!resolution.sessionId) return;
  // A window that only ever showed the compact bubble never subscribes, so the
  // reset listener must not depend on a subscriber being mounted.
  installConversationResetListener();
  const rest = resolutions.filter(item => item.sessionId !== resolution.sessionId);
  emit([...rest, resolution]);
}

export function confirmMiniGameInviteResolution(sessionId: string) {
  if (!resolutions.some(item => item.sessionId === sessionId) || resolutions.length <= MAX_RESOLUTIONS) return;
  emit(resolutions.slice(-MAX_RESOLUTIONS));
}

export const MAX_MINI_GAME_INVITE_RESOLUTIONS = MAX_RESOLUTIONS;

export function getMiniGameInviteResolutionsForTests() {
  return resolutions;
}

export function settleMiniGameInviteResolution(sessionId: string) {
  if (!resolutions.some(item => item.sessionId === sessionId && !item.settled)) return;
  emit(resolutions.map(item => (item.sessionId === sessionId ? { ...item, settled: true } : item)));
}

export function dropMiniGameInviteResolution(sessionId: string) {
  if (!resolutions.some(item => item.sessionId === sessionId)) return;
  emit(resolutions.filter(item => item.sessionId !== sessionId));
}

export function useMiniGameInviteResolutions() {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/**
 * The card is drawn after the last message on screen, so that is its anchor.
 * Messages hidden by a cleared screen do not count.
 */
export function findInviteAnchorMessageId(
  messages: readonly ChatMessage[],
  isMessageHidden: (message: ChatMessage) => boolean = () => false,
): string | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message && hasVisibleMessageContent(message) && !isMessageHidden(message)) return message.id;
  }
  return null;
}

/**
 * Shared by the full card and the compact bubble. Returns a recorder to call
 * from the option click. The record only survives if the host really took the
 * choice: when the prompt is still shown on the next frame (host ignored the
 * click) or comes back later (request failed and was rolled back), it is
 * dropped so the live card is the only thing on screen.
 */
export function useMiniGameInviteResolutionRecorder(activeSessionId: string | null) {
  const activeSessionRef = useRef<string | null>(null);
  const { isMessageHidden } = useChatScreenVisibility();
  const isMessageHiddenRef = useRef(isMessageHidden);
  isMessageHiddenRef.current = isMessageHidden;
  useEffect(() => {
    const previous = activeSessionRef.current;
    activeSessionRef.current = activeSessionId;
    if (activeSessionId && activeSessionId !== previous) dropMiniGameInviteResolution(activeSessionId);
  }, [activeSessionId]);
  return useCallback((options: {
    prompt: NonNullable<ChoicePrompt>;
    option: ChoiceOption;
    messages: readonly ChatMessage[];
    settled: boolean;
  }) => {
    const sessionId = options.prompt.sessionId || '';
    // With nothing on screen to sit under (empty or cleared chat), the card
    // simply goes away as before rather than leaving a line pinned to the bottom.
    const anchorMessageId = findInviteAnchorMessageId(options.messages, isMessageHiddenRef.current);
    if (!sessionId || !anchorMessageId) return;
    recordMiniGameInviteResolution({
      sessionId,
      choice: options.option.choice,
      gameType: options.prompt.gameType || '',
      label: options.option.label,
      anchorMessageId,
      prompt: options.prompt,
      settled: options.settled,
    });
    requestAnimationFrame(() => {
      if (activeSessionRef.current === sessionId) dropMiniGameInviteResolution(sessionId);
      else confirmMiniGameInviteResolution(sessionId);
    });
  }, []);
}

export function resetMiniGameInviteResolutionsForTests() {
  emit([]);
}
