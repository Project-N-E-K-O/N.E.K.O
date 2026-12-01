import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { i18n } from './i18n';
import RecommendationIcon from './RecommendationIcon';
import type { ChoiceOption, ChoicePrompt } from './message-schema';
import { settleMiniGameInviteResolution, type MiniGameInviteResolution } from './miniGameInviteResolutions';

// Display order is fixed regardless of the order the backend sends:
// accept first, then "later", then decline.
const CHOICE_ORDER: Record<string, number> = { accept: 0, later: 1, decline: 2 };
// Drawn as same-size strokes (✓ / ◷ / ✕) so the three icons share one size and
// ink; text glyphs for these differ a lot between system fonts.
const CHOICE_ICONS: Record<string, ReactNode> = {
  accept: <path d="m3.5 8.2 3 3 6-6.4" />,
  later: <><circle cx="8" cy="8" r="5.6" /><path d="M8 4.9V8l2.1 1.4" /></>,
  decline: <path d="m4.6 4.6 6.8 6.8m0-6.8-6.8 6.8" />,
};
const CHOICE_SUFFIX: Record<string, string> = { accept: 'Accept', decline: 'Decline', later: 'Later' };

/** Selected button highlight before the other buttons are gone. */
export const MINI_GAME_INVITE_SELECT_MS = 120;
/** Card height collapse into the one-line trace (ease-out, no overshoot). */
export const MINI_GAME_INVITE_COLLAPSE_MS = 220;

function inviteOptionPrefix(gameType: string | undefined) {
  if (gameType === 'watch-together') return 'chat.watchTogetherInviteOption';
  if (gameType === 'theater') return 'chat.theaterInviteOption';
  return 'chat.miniGameInviteOption';
}

export function resolveMiniGameInviteOptionLabel(gameType: string | undefined, choice: string, fallback: string): string {
  const suffix = CHOICE_SUFFIX[choice];
  return suffix ? i18n(`${inviteOptionPrefix(gameType)}${suffix}`, fallback) : fallback;
}

export function orderMiniGameInviteOptions(options: ChoiceOption[]): ChoiceOption[] {
  return options
    .slice(0, 3)
    .map((option, index) => ({ option, index }))
    .sort((a, b) => ((CHOICE_ORDER[a.option.choice] ?? 3) - (CHOICE_ORDER[b.option.choice] ?? 3)) || (a.index - b.index))
    .map(item => item.option);
}

function prefersReducedMotion() {
  try {
    return typeof window !== 'undefined'
      && typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  } catch {
    return false;
  }
}

function ChoiceIcon({ choice }: { choice: string }) {
  const icon = CHOICE_ICONS[choice];
  return icon ? (
    <svg className="mini-game-invite-choice-icon" data-choice-icon={choice} aria-hidden="true" viewBox="0 0 16 16"
      fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
      {icon}
    </svg>
  ) : null;
}

export default function MiniGameInvitePrompt({ prompt, presentation, disabled = false, selectedChoice, onSelect }: {
  prompt: NonNullable<ChoicePrompt>;
  presentation: 'card' | 'bubble';
  disabled?: boolean;
  /** Set while the card plays its exit after a choice. */
  selectedChoice?: string;
  onSelect: (option: ChoiceOption) => void;
}) {
  // Watch together is an invitation to a video, not a game round.
  const watchTogether = prompt.gameType === 'watch-together';
  // The character's line stays inside the story, so the card is what says that
  // accepting opens the theater.
  const theater = prompt.gameType === 'theater';
  const title = watchTogether
    ? i18n('chat.watchTogetherInviteTitle', 'Watch together')
    : theater
      ? i18n('chat.theaterInviteTitle', 'Theater')
      : i18n('chat.miniGameInviteTitle', 'Game invitation');
  const hint = watchTogether
    ? i18n('chat.watchTogetherInviteHint', "Pick a video and I'll watch it with you")
    : theater
      ? i18n('chat.theaterInviteHint', 'Accepting opens the theater; you can leave any time.')
      : i18n('chat.miniGameInviteHint', 'Shall we play together?');
  return (
    <section className={`mini-game-invite mini-game-invite-${presentation}`}
      data-invite-session-id={prompt.sessionId} data-compact-no-drag="true"
      data-invite-selected={selectedChoice || undefined}
      data-compact-hit-region={presentation === 'bubble' ? 'true' : undefined}
      data-compact-hit-region-id={presentation === 'bubble' ? `choice:mini-game:${prompt.sessionId || 'pending'}` : undefined}
      data-compact-hit-region-kind={presentation === 'bubble' ? 'choice' : undefined}
      aria-label={title}>
      <header className="mini-game-invite-heading">
        <span className="mini-game-invite-icon neko-recommendation-icon" aria-hidden="true"><RecommendationIcon kind={watchTogether ? 'video' : 'game'} /></span>
        <div>
          <strong>{title}</strong>
          <p>{hint}</p>
        </div>
      </header>
      <div className="mini-game-invite-actions" role="group"
        aria-label={i18n('chat.miniGameInviteOptionsAriaLabel', 'Mini-game invite options')}>
        {orderMiniGameInviteOptions(prompt.options).map(option => {
          const label = resolveMiniGameInviteOptionLabel(prompt.gameType, option.choice, option.label);
          const selected = !!selectedChoice && option.choice === selectedChoice;
          return (
            <button key={option.choice} type="button"
              className={`mini-game-invite-action${selected ? ' is-selected' : ''}`}
              data-invite-choice={option.choice} aria-label={label}
              disabled={disabled || !!selectedChoice}
              onClick={() => onSelect(option)}>
              <ChoiceIcon choice={option.choice} />
              <span className="mini-game-invite-action-label">{label}</span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

/** Lays an invite surface out in the assistant message column. */
export function MiniGameInviteRow({ resolvedSessionId, phase, children }: {
  /** Set on an answered invitation's row; its own attribute so selectors for live cards don't match it. */
  resolvedSessionId?: string;
  phase?: string;
  children: ReactNode;
}) {
  return (
    <article className="message-row message-row-assistant mini-game-invite-row"
      data-invite-resolved-session-id={resolvedSessionId || undefined} data-invite-phase={phase}>
      <div className="avatar avatar-placeholder" aria-hidden="true" />
      <div className="message-stack mini-game-invite-stack">{children}</div>
    </article>
  );
}

type ResolutionPhase = 'selecting' | 'collapsing' | 'collapsed';

/**
 * An answered invitation: plays highlight -> fade -> height collapse once, then
 * stays as a one-line trace. Already-settled records and reduced-motion users
 * get the collapsed line directly.
 */
export function MiniGameInviteResolutionRow({ resolution }: { resolution: MiniGameInviteResolution }) {
  const { sessionId } = resolution;
  const [phase, setPhase] = useState<ResolutionPhase>(
    () => (resolution.settled || prefersReducedMotion() ? 'collapsed' : 'selecting'),
  );
  const collapseRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (phase === 'collapsed') {
      settleMiniGameInviteResolution(sessionId);
      return undefined;
    }
    const timer = window.setTimeout(
      () => setPhase(phase === 'selecting' ? 'collapsing' : 'collapsed'),
      phase === 'selecting' ? MINI_GAME_INVITE_SELECT_MS : MINI_GAME_INVITE_COLLAPSE_MS,
    );
    return () => window.clearTimeout(timer);
  }, [phase, sessionId]);

  // Leaving mid-animation (surface switch, list re-mount) must not replay it.
  useEffect(() => () => settleMiniGameInviteResolution(sessionId), [sessionId]);

  useLayoutEffect(() => {
    if (phase !== 'collapsing') return;
    const element = collapseRef.current;
    if (!element) return;
    // Pin the current height, then transition to the trace line height.
    element.style.height = `${element.offsetHeight}px`;
    void element.offsetHeight;
    element.style.height = 'var(--mini-game-invite-resolved-height)';
  }, [phase]);

  const label = resolveMiniGameInviteOptionLabel(resolution.gameType, resolution.choice, resolution.label);
  return (
    <MiniGameInviteRow resolvedSessionId={sessionId} phase={phase}>
      {phase === 'collapsed' ? (
        <div className="mini-game-invite-resolved" data-invite-resolved-choice={resolution.choice}>
          <ChoiceIcon choice={resolution.choice} />
          <span className="mini-game-invite-resolved-label">{label}</span>
        </div>
      ) : (
        <div ref={collapseRef} className="mini-game-invite-collapse">
          <MiniGameInvitePrompt prompt={resolution.prompt} presentation="card"
            selectedChoice={resolution.choice} onSelect={() => undefined} />
        </div>
      )}
    </MiniGameInviteRow>
  );
}
