import { i18n } from './i18n';
import RecommendationIcon from './RecommendationIcon';
import type { ChoiceOption, ChoicePrompt } from './message-schema';

export default function MiniGameInvitePrompt({ prompt, presentation, disabled = false, onSelect }: {
  prompt: NonNullable<ChoicePrompt>;
  presentation: 'card' | 'bubble';
  disabled?: boolean;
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
  const optionPrefix = watchTogether
    ? 'chat.watchTogetherInviteOption'
    : theater
      ? 'chat.theaterInviteOption'
      : 'chat.miniGameInviteOption';
  const choiceSuffix: Record<string, string> = {
    accept: 'Accept',
    decline: 'Decline',
    later: 'Later',
  };
  const resolveOptionLabel = (choice: string, fallback: string): string => (
    choiceSuffix[choice] ? i18n(`${optionPrefix}${choiceSuffix[choice]}`, fallback) : fallback
  );
  return (
    <section className={`mini-game-invite mini-game-invite-${presentation}`}
      data-invite-session-id={prompt.sessionId} data-compact-no-drag="true"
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
        {prompt.options.slice(0, 3).map(option => {
          const label = resolveOptionLabel(option.choice, option.label);
          return (
            <button key={option.choice} type="button" className="mini-game-invite-action"
              data-invite-choice={option.choice} aria-label={label} disabled={disabled}
              onClick={() => onSelect(option)}>
              <span aria-hidden="true">{({ accept: '√', decline: '×', later: '◷' } as Record<string, string>)[option.choice]}</span>
              <span>{label}</span>
            </button>
          );
        })}
      </div>
    </section>
  );
}
