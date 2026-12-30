import { fireEvent, render, screen } from '@testing-library/react';
import App from '../App';
import { parseChatWindowProps, type ChoicePrompt } from '../message-schema';

const question: ChoicePrompt = {
  source: 'new_user_icebreaker',
  sessionId: 'first-day',
  day1SeatHint: 'seat',
  options: [{ choice: 'A', label: 'Come sit here' }, { choice: 'B', label: 'No scratching' }],
};

describe.each(['compact', 'full'] as const)('first-day reply hints in %s chat', mode => {
  it('opens the existing composer without sending, selecting or clearing the draft', () => {
    const onChoiceSelect = vi.fn();
    const onComposerSubmit = vi.fn();
    const props = parseChatWindowProps({ chatSurfaceMode: mode, choicePrompt: question });
    const { rerender } = render(<App {...props} onChoiceSelect={onChoiceSelect} onComposerSubmit={onComposerSubmit} />);
    expect(screen.getByText('Try writing your own action and see how she reacts.')).toBeVisible();
    const write = screen.getByRole('button', { name: 'Write my own' });
    expect(document.querySelectorAll('.composer-choice-option')).toHaveLength(2);
    fireEvent.click(write);
    const field = screen.getByPlaceholderText('Say something or describe what you do…');
    expect(field).toHaveFocus();
    fireEvent.change(field, { target: { value: 'Here' } });
    fireEvent.click(write);
    expect(field).toHaveFocus();
    expect(field).toHaveValue('Here');
    expect(onChoiceSelect).not.toHaveBeenCalled();
    expect(onComposerSubmit).not.toHaveBeenCalled();
    rerender(<App chatSurfaceMode={mode} choicePrompt={null} inputPlaceholder="Regular message" />);
    expect(screen.queryByRole('button', { name: 'Write my own' })).not.toBeInTheDocument();
    expect(screen.getByPlaceholderText('Regular message')).toHaveValue('Here');
  });

  it.each([0, 1])('shows the hiding hint on its own and preserves choice %s and a custom draft', index => {
    const onChoiceSelect = vi.fn(), onComposerSubmit = vi.fn();
    const options = [{ choice: 'A', label: 'Under the cushion' }, { choice: 'B', label: 'Behind her ear' }];
    const props = parseChatWindowProps({
      chatSurfaceMode: mode, choicePrompt: { ...question, day1SeatHint: 'hide', options },
    });
    render(<App {...props} onChoiceSelect={onChoiceSelect} onComposerSubmit={onComposerSubmit} />);
    expect(screen.getByText('Try another spot. See how she reacts!')).toBeVisible();
    expect(document.querySelectorAll('.icebreaker-reply-hint')).toHaveLength(1);
    const write = screen.getByRole('button', { name: 'Write my own' });
    fireEvent.click(write);
    const field = screen.getByPlaceholderText('(I slip the candy into…)');
    expect(field).toHaveValue('');
    fireEvent.change(field, { target: { value: 'Inside the teacup' } });
    fireEvent.click(write);
    expect(field).toHaveFocus();
    expect(field).toHaveValue('Inside the teacup');
    expect(onChoiceSelect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: options[index].label }));
    expect(onChoiceSelect).toHaveBeenCalledExactlyOnceWith(options[index], question.source);
    expect(onComposerSubmit).not.toHaveBeenCalled();
  });

  it('keeps both normal answers working without promising a gesture when motion is off', () => {
    const onChoiceSelect = vi.fn();
    render(<App chatSurfaceMode={mode} choicePrompt={{ ...question, day1SeatHint: 'reply' }}
      onChoiceSelect={onChoiceSelect} />);
    expect(screen.getByText('Pick a reply or write your own action.')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'No scratching' }));
    expect(onChoiceSelect).toHaveBeenCalledExactlyOnceWith(question.options[1], question.source);
  });

  it('does not add a hint to later prompts, unrelated choices or locked input', () => {
    for (const props of [
      { choicePrompt: { ...question, day1SeatHint: undefined } },
      { choicePrompt: { ...question, source: 'galgame' as const } },
      { choicePrompt: { ...question, day1SeatHint: 'hide' as const, source: 'galgame' as const } },
      { choicePrompt: { ...question, day1SeatHint: 'hide' as const }, composerDisabled: true },
      { choicePrompt: question, composerDisabled: true },
      { choicePrompt: question, catLocalTextOnly: true },
    ]) {
      const { unmount } = render(<App chatSurfaceMode={mode} {...props} />);
      expect(document.querySelector('.icebreaker-reply-hint')).toBeNull();
      expect(screen.queryByPlaceholderText('Say something or describe what you do…')).toBeNull();
      expect(screen.queryByPlaceholderText('(I slip the candy into…)')).toBeNull();
      unmount();
    }
  });
});
