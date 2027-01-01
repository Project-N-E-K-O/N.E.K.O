import { i18n } from '../i18n';
import type { ChoicePrompt } from '../message-schema';

// Use the pet's question marker on both chat surfaces, including after a reload.
export function seatReplyCopy(prompt: ChoicePrompt | null) {
  if (prompt?.source !== 'new_user_icebreaker' || !prompt.day1SeatHint) return null;
  const write = i18n('chat.icebreakerWrite', 'Write my own');
  if (prompt.day1SeatHint === 'hide') {
    return {
      hint: i18n('chat.icebreakerHideHint', 'Try another spot. See how she reacts!'),
      write,
      placeholder: i18n('chat.icebreakerHidePlaceholder', '(I slip the candy into…)'),
    };
  }
  return {
    hint: prompt.day1SeatHint === 'seat'
      ? i18n('chat.icebreakerSeatHint', 'Try writing your own action and see how she reacts.')
      : i18n('chat.icebreakerReplyHint', 'Pick a reply or write your own action.'),
    write,
    placeholder: i18n('chat.icebreakerSeatPlaceholder', 'Say something or describe what you do…'),
  };
}

export function SeatReplyHint({ copy, onWrite }: {
  copy: NonNullable<ReturnType<typeof seatReplyCopy>>;
  onWrite: () => void;
}) {
  return (
    <div className="icebreaker-reply-hint">
      <span>{copy.hint}</span>
      <button type="button" onClick={onWrite}>{copy.write}</button>
    </div>
  );
}
