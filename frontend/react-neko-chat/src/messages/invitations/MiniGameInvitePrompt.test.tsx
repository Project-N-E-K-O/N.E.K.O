import { act, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import App from '../../App';
import { parseChatMessage, type ChatMessage, type ChoicePrompt } from '../../message-schema';
import { MINI_GAME_INVITE_COLLAPSE_MS, MINI_GAME_INVITE_SELECT_MS } from './MiniGameInvitePrompt';
import {
  getMiniGameInviteResolutionsForTests,
  MAX_MINI_GAME_INVITE_RESOLUTIONS,
  recordMiniGameInviteResolution,
  resetMiniGameInviteResolutionsForTests,
} from './miniGameInviteResolutions';
import styles from '../../styles.css?inline';

const prompt: NonNullable<ChoicePrompt> = {
  source: 'mini_game_invite', sessionId: 'invite-test', gameType: 'soccer',
  options: [
    { choice: 'accept', label: 'Play now' },
    { choice: 'decline', label: 'Skip' },
    { choice: 'later', label: 'Later' },
  ],
};

describe('mini-game invitation surfaces', () => {
  beforeEach(() => {
    window.localStorage.clear();
    resetMiniGameInviteResolutionsForTests();
  });

  it('places one full card in the conversation, outside the composer, even without messages', () => {
    const { container } = render(<App chatSurfaceMode="full" messages={[]} choicePrompt={prompt} />);
    expect(container.querySelectorAll('.message-list .mini-game-invite-card')).toHaveLength(1);
    expect(container.querySelector('.composer-panel .mini-game-invite')).toBeNull();
    expect(container.querySelector('.composer-choice-slot.is-mini_game_invite')).toBeNull();
    expect(screen.getAllByRole('button', { name: /Play now|Skip|Later/ })).toHaveLength(3);
  });

  it('keeps one compact bubble with the same invitation when switching layouts', () => {
    const props = { messages: [], choicePrompt: prompt };
    const { rerender } = render(<App {...props} chatSurfaceMode="full" />);
    rerender(<App {...props} chatSurfaceMode="compact" />);
    const bubble = document.body.querySelector('.compact-chat-choice-anchor .mini-game-invite-bubble');
    expect(bubble).toHaveAttribute('data-invite-session-id', 'invite-test');
    expect(bubble).toHaveAttribute('data-compact-hit-region', 'true');
    expect(document.body.querySelector('.mini-game-invite-card')).toBeNull();
    rerender(<App {...props} chatSurfaceMode="full" />);
    expect(document.body.querySelector('.mini-game-invite-bubble')).toBeNull();
    expect(document.body.querySelector('.mini-game-invite-card')).toHaveAttribute('data-invite-session-id', 'invite-test');
  });

  it.each(['full', 'compact'] as const)('routes all three %s choices through the existing invitation callback', mode => {
    for (const option of prompt.options) {
      const onChoiceSelect = vi.fn();
      const { unmount } = render(<App chatSurfaceMode={mode} messages={[]} choicePrompt={prompt} onChoiceSelect={onChoiceSelect} />);
      fireEvent.click(screen.getByRole('button', { name: option.label }));
      fireEvent.click(screen.getByRole('button', { name: option.label }));
      expect(onChoiceSelect).toHaveBeenCalledExactlyOnceWith(option, 'mini_game_invite');
      unmount();
    }
  });

  it.each(['full', 'compact'] as const)('respects disabled state and resolved/failed prompt updates in %s', mode => {
    const onChoiceSelect = vi.fn();
    const { rerender } = render(<App chatSurfaceMode={mode} choicePrompt={prompt} composerDisabled onChoiceSelect={onChoiceSelect} />);
    for (const option of prompt.options) {
      expect(screen.getByRole('button', { name: option.label })).toBeDisabled();
      fireEvent.click(screen.getByRole('button', { name: option.label }));
    }
    expect(onChoiceSelect).not.toHaveBeenCalled();
    rerender(<App chatSurfaceMode={mode} choicePrompt={null} />);
    expect(document.body.querySelector('.mini-game-invite')).toBeNull();
    rerender(<App chatSurfaceMode={mode} choicePrompt={prompt} onChoiceSelect={onChoiceSelect} />);
    expect(screen.getByRole('button', { name: 'Play now' })).toBeEnabled();
  });

  it.each(['full', 'compact', 'minimized'] as const)('does not expose game choices in restricted %s surfaces', mode => {
    render(<App chatSurfaceMode={mode} choicePrompt={prompt} catLocalTextOnly />);
    expect(document.body.querySelector('.mini-game-invite')).toBeNull();
  });

  it('keeps non-game choice prompts on their existing path', () => {
    render(<App chatSurfaceMode="full" choicePrompt={{ source: 'new_user_icebreaker', options: [{ choice: 'chat', label: 'Chat first' }] }} />);
    expect(document.body.querySelector('.mini-game-invite')).toBeNull();
    expect(screen.getByRole('button', { name: 'Chat first' })).toHaveClass('composer-choice-option');
  });

  it.each(['full', 'compact'] as const)('titles a watch-together invitation as a video in %s, other games unchanged', mode => {
    const { unmount } = render(<App chatSurfaceMode={mode} messages={[]} choicePrompt={{ ...prompt, gameType: 'watch-together' }} />);
    const invite = document.body.querySelector('.mini-game-invite');
    expect(invite).toHaveAttribute('aria-label', 'Watch together');
    expect(invite).toHaveTextContent("Pick a video and I'll watch it with you");
    // Watch together shows the shared "watch" icon; a game invitation shows the gamepad ("play").
    expect(invite?.querySelector('.mini-game-invite-icon svg[data-nk-icon="watch"]')).not.toBeNull();
    unmount();
    render(<App chatSurfaceMode={mode} messages={[]} choicePrompt={prompt} />);
    expect(document.body.querySelector('.mini-game-invite')).toHaveAttribute('aria-label', 'Game invitation');
    expect(document.body.querySelector('.mini-game-invite-icon svg[data-nk-icon="watch"]')).toBeNull();
    expect(document.body.querySelector('.mini-game-invite-icon svg[data-nk-icon="play"]')).not.toBeNull();
  });

  it.each(['full', 'compact'] as const)('titles a theater invitation as the theater in %s', mode => {
    render(<App chatSurfaceMode={mode} messages={[]} choicePrompt={{ ...prompt, gameType: 'theater' }} />);
    const invite = document.body.querySelector('.mini-game-invite');
    // The spoken line stays in the story, so the card says what accepting opens.
    expect(invite).toHaveAttribute('aria-label', 'Theater');
    expect(invite).toHaveTextContent('Accepting opens the theater; you can leave any time.');
    expect(invite).not.toHaveTextContent('Shall we play together?');
    // The theater has its own icon (masks), not the gamepad.
    expect(invite?.querySelector('.mini-game-invite-icon svg[data-nk-icon="theater"]')).not.toBeNull();
  });

  it('localizes option labels via frontend i18n keys by gameType and choice', () => {
    const dict: Record<string, string> = {
      'chat.miniGameInviteOptionAccept': '来玩吧',
      'chat.miniGameInviteOptionDecline': '先不玩',
      'chat.miniGameInviteOptionLater': '待会儿',
      'chat.theaterInviteOptionAccept': '去看戏',
      'chat.theaterInviteOptionDecline': '这次不去',
      'chat.theaterInviteOptionLater': '稍后再说',
      'chat.watchTogetherInviteOptionAccept': '一起看！',
      'chat.watchTogetherInviteOptionDecline': '不想看',
      'chat.watchTogetherInviteOptionLater': '一会儿',
    };
    const origT = (window as unknown as Record<string, unknown>).t;
    (window as unknown as Record<string, unknown>).t = (key: string) => dict[key] ?? key;
    try {
      const { rerender } = render(<App chatSurfaceMode="full" messages={[]} choicePrompt={prompt} />);
      expect(screen.getByRole('button', { name: '来玩吧' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '先不玩' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '待会儿' })).toBeInTheDocument();

      rerender(<App chatSurfaceMode="full" messages={[]} choicePrompt={{ ...prompt, gameType: 'theater' }} />);
      expect(screen.getByRole('button', { name: '去看戏' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '这次不去' })).toBeInTheDocument();

      rerender(<App chatSurfaceMode="full" messages={[]} choicePrompt={{ ...prompt, gameType: 'watch-together' }} />);
      expect(screen.getByRole('button', { name: '一起看！' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '不想看' })).toBeInTheDocument();
    } finally {
      if (origT === undefined) delete (window as unknown as Record<string, unknown>).t;
      else (window as unknown as Record<string, unknown>).t = origT;
    }
  });
});

const inviteLine = parseChatMessage({
  id: 'assistant-invite-line', role: 'assistant', author: 'Neko', time: '10:01',
  blocks: [{ type: 'text', text: 'Want to play a round of soccer with me?' }],
}) as ChatMessage;
const laterLine = parseChatMessage({
  id: 'assistant-later-line', role: 'assistant', author: 'Neko', time: '10:05',
  blocks: [{ type: 'text', text: 'Something else entirely.' }],
}) as ChatMessage;

function mockReducedMotion(reduce: boolean) {
  const original = window.matchMedia;
  window.matchMedia = ((query: string) => ({
    matches: reduce && query.includes('prefers-reduced-motion: reduce'),
    media: query, onchange: null,
    addListener: () => {}, removeListener: () => {},
    addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
  return () => { window.matchMedia = original; };
}

// Mirrors the host: a taken choice clears the prompt right away.
function HostHarness({ mode = 'full', initialMessages = [inviteLine], hostTakesChoice = true }: {
  mode?: 'full' | 'compact';
  initialMessages?: ChatMessage[];
  hostTakesChoice?: boolean;
}) {
  const [choicePrompt, setChoicePrompt] = useState<ChoicePrompt | null>(prompt);
  const [messages, setMessages] = useState(initialMessages);
  const [surface, setSurface] = useState(mode);
  return (
    <>
      <button type="button" data-testid="restore-prompt" onClick={() => setChoicePrompt(prompt)} />
      <button type="button" data-testid="clear-prompt" onClick={() => setChoicePrompt(null)} />
      <button type="button" data-testid="add-message" onClick={() => setMessages(prev => [...prev, laterLine])} />
      <button type="button" data-testid="to-full" onClick={() => setSurface('full')} />
      <button type="button" data-testid="to-compact" onClick={() => setSurface('compact')} />
      <App chatSurfaceMode={surface} messages={messages} choicePrompt={choicePrompt}
        onChoiceSelect={() => { if (hostTakesChoice) setChoicePrompt(null); }} />
    </>
  );
}

function inviteRow() {
  return document.body.querySelector<HTMLElement>('.mini-game-invite-row[data-invite-resolved-session-id="invite-test"]');
}

describe('mini-game invitation layout', () => {
  beforeEach(() => resetMiniGameInviteResolutionsForTests());

  it('lays the full card out in the assistant message column, like the bubble above it', () => {
    const { container } = render(<App chatSurfaceMode="full" messages={[inviteLine]} choicePrompt={prompt} />);
    const card = container.querySelector('.mini-game-invite-card');
    const stack = card?.parentElement;
    expect(stack).toHaveClass('message-stack', 'mini-game-invite-stack');
    expect(stack?.parentElement).toHaveClass('message-row', 'message-row-assistant', 'mini-game-invite-row');
    expect(stack?.previousElementSibling).toHaveClass('avatar', 'avatar-placeholder');
  });

  it.each(['full', 'compact'] as const)('orders the %s buttons accept / later / decline with one icon each', mode => {
    render(<App chatSurfaceMode={mode} messages={[]} choicePrompt={prompt} />);
    const buttons = [...document.body.querySelectorAll<HTMLElement>('.mini-game-invite-actions .mini-game-invite-action')];
    expect(buttons.map(button => button.dataset.inviteChoice)).toEqual(['accept', 'later', 'decline']);
    for (const button of buttons) {
      const icons = button.querySelectorAll('svg.mini-game-invite-choice-icon');
      expect(icons).toHaveLength(1);
      expect(icons[0]).toHaveAttribute('data-choice-icon', button.dataset.inviteChoice);
      expect(button.querySelector('.mini-game-invite-action-label')).not.toBeNull();
    }
  });

  it('gives the three buttons equal columns in one row, stacking only when the card is narrow', () => {
    const rule = (selector: string) => {
      const match = styles.match(new RegExp(`(?:^|\\n)${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`));
      return match?.[1] || '';
    };
    expect(rule('.mini-game-invite-actions')).toMatch(/display: grid;.*grid-auto-flow: column;.*grid-auto-columns: minmax\(0, 1fr\)/);
    expect(rule('.mini-game-invite-action')).toMatch(/width: 100%/);
    // Only the full card may stack (narrow window); the compact bubble's slot has a height cap.
    expect(styles).toMatch(/\.mini-game-invite-card \{ container-type: inline-size; \}\s*@container \(max-width: 239px\) \{\s*\.mini-game-invite-card \.mini-game-invite-actions \{ grid-auto-flow: row;/);
    expect(styles).not.toMatch(/\.mini-game-invite \{ container-type/);
  });

  it('plays the pick highlight and the fade as keyframes, since the exiting card is a fresh mount', () => {
    expect(styles).toMatch(/\.mini-game-invite\[data-invite-selected\] \.mini-game-invite-action\.is-selected \{[^}]*animation: mini-game-invite-pick 120ms ease-out;/);
    expect(styles).toMatch(/\.mini-game-invite\[data-invite-selected\] \.mini-game-invite-action:not\(\.is-selected\) \{[^}]*animation: mini-game-invite-fade-out 120ms ease-out;/);
    expect(styles).toMatch(/@keyframes mini-game-invite-fade-out \{ from \{ opacity: 1; \} to \{ opacity: 0; \} \}/);
  });

  it('turns off every invite transition under prefers-reduced-motion', () => {
    expect(styles).toMatch(/@media \(prefers-reduced-motion: reduce\) \{\s*\.mini-game-invite-action,\s*\.mini-game-invite-collapse,\s*\.mini-game-invite-collapse > \.mini-game-invite,[^{]*\.mini-game-invite\[data-invite-selected\] \.mini-game-invite-action\.is-selected,\s*\.mini-game-invite\[data-invite-selected\] \.mini-game-invite-action:not\(\.is-selected\) \{ transition: none; animation: none; \}/);
  });
});

describe('mini-game invitation trace store', () => {
  it('clears records on a conversation reset even when nothing ever subscribed (compact-only window)', async () => {
    vi.resetModules();
    const store = await import('./miniGameInviteResolutions');
    store.recordMiniGameInviteResolution({ sessionId: 'compact-only', choice: 'accept', gameType: 'soccer', label: 'Play now',
      anchorMessageId: 'assistant-invite-line', prompt, settled: true });
    expect(store.getMiniGameInviteResolutionsForTests()).toHaveLength(1);
    window.dispatchEvent(new CustomEvent('react-chat-window:messages-cleared'));
    expect(store.getMiniGameInviteResolutionsForTests()).toHaveLength(0);
  });
});

describe('mini-game invitation collapse after a choice', () => {
  let restoreMotion: () => void = () => {};
  beforeEach(() => {
    resetMiniGameInviteResolutionsForTests();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame'] });
  });
  afterEach(() => {
    vi.useRealTimers();
    restoreMotion();
  });

  it('highlights the pick, collapses the card, then leaves one line after the invitation message', () => {
    restoreMotion = mockReducedMotion(false);
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Later' }));

    expect(inviteRow()).toHaveAttribute('data-invite-phase', 'selecting');
    const picked = inviteRow()?.querySelector('.mini-game-invite-action.is-selected');
    expect(picked).toHaveAttribute('data-invite-choice', 'later');
    expect(inviteRow()?.querySelectorAll('.mini-game-invite-action.is-selected')).toHaveLength(1);

    act(() => { vi.advanceTimersByTime(MINI_GAME_INVITE_SELECT_MS); });
    expect(inviteRow()).toHaveAttribute('data-invite-phase', 'collapsing');
    expect(inviteRow()?.querySelector<HTMLElement>('.mini-game-invite-collapse')?.style.height)
      .toBe('var(--mini-game-invite-resolved-height)');

    act(() => { vi.advanceTimersByTime(MINI_GAME_INVITE_COLLAPSE_MS); });
    expect(inviteRow()).toHaveAttribute('data-invite-phase', 'collapsed');
    expect(inviteRow()?.querySelector('.mini-game-invite')).toBeNull();
    const line = inviteRow()?.querySelector('.mini-game-invite-resolved');
    expect(line).toHaveTextContent('Later');
    // The trace uses its own attributes, so selectors for live cards/buttons skip it.
    expect(line).toHaveAttribute('data-invite-resolved-choice', 'later');
    expect(document.body.querySelector('[data-invite-choice]')).toBeNull();
    expect(document.body.querySelector('[data-invite-session-id]')).toBeNull();
    expect(line?.querySelector('svg[data-choice-icon="later"]')).not.toBeNull();
    expect(inviteRow()?.previousElementSibling).toHaveAttribute('data-message-id', 'assistant-invite-line');
  });

  it('keeps the line under its message when the conversation moves on', () => {
    restoreMotion = mockReducedMotion(true);
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    fireEvent.click(screen.getByTestId('add-message'));
    expect(inviteRow()?.previousElementSibling).toHaveAttribute('data-message-id', 'assistant-invite-line');
    expect(inviteRow()?.nextElementSibling).toHaveAttribute('data-message-id', 'assistant-later-line');
  });

  it('switches straight to the collapsed line with reduced motion', () => {
    restoreMotion = mockReducedMotion(true);
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Skip' }));
    expect(inviteRow()).toHaveAttribute('data-invite-phase', 'collapsed');
    expect(inviteRow()?.querySelector('.mini-game-invite-collapse')).toBeNull();
    expect(inviteRow()?.querySelector('.mini-game-invite-resolved')).toHaveTextContent('Skip');
  });

  it('shows an already answered invitation collapsed when the history is drawn again', () => {
    restoreMotion = mockReducedMotion(false);
    const { unmount } = render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    act(() => { vi.advanceTimersByTime(MINI_GAME_INVITE_SELECT_MS + MINI_GAME_INVITE_COLLAPSE_MS); });
    fireEvent.click(screen.getByTestId('to-compact'));
    fireEvent.click(screen.getByTestId('to-full'));
    expect(inviteRow()).toHaveAttribute('data-invite-phase', 'collapsed');
    unmount();
    render(<App chatSurfaceMode="full" messages={[inviteLine]} choicePrompt={null} />);
    expect(inviteRow()).toHaveAttribute('data-invite-phase', 'collapsed');
    expect(inviteRow()?.querySelector('.mini-game-invite-resolved')).toHaveTextContent('Play now');
  });

  it('does not replay the animation when the surface switches mid-collapse', () => {
    restoreMotion = mockReducedMotion(false);
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    fireEvent.click(screen.getByTestId('to-compact'));
    fireEvent.click(screen.getByTestId('to-full'));
    expect(inviteRow()).toHaveAttribute('data-invite-phase', 'collapsed');
  });

  it('shows a choice made in the compact bubble collapsed in the full history', () => {
    restoreMotion = mockReducedMotion(false);
    render(<HostHarness mode="compact" />);
    fireEvent.click(screen.getByRole('button', { name: 'Skip' }));
    act(() => { vi.advanceTimersByTime(16); });
    fireEvent.click(screen.getByTestId('to-full'));
    expect(inviteRow()).toHaveAttribute('data-invite-phase', 'collapsed');
    expect(inviteRow()?.querySelector('.mini-game-invite-resolved')).toHaveTextContent('Skip');
  });

  it('leaves no trace when the host keeps the prompt (click ignored)', () => {
    restoreMotion = mockReducedMotion(false);
    render(<HostHarness hostTakesChoice={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    act(() => { vi.advanceTimersByTime(16); });
    expect(document.body.querySelector('.mini-game-invite-resolved')).toBeNull();
    expect(document.body.querySelectorAll('.mini-game-invite-row')).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Play now' })).toBeEnabled();
    // Dismissed later by another window: no choice was taken here, so no trace.
    fireEvent.click(screen.getByTestId('clear-prompt'));
    expect(document.body.querySelector('.mini-game-invite-row')).toBeNull();
  });

  it('keeps a full set of older traces when an ignored click would have been the 21st', () => {
    restoreMotion = mockReducedMotion(true);
    const older = Array.from({ length: MAX_MINI_GAME_INVITE_RESOLUTIONS }, (_, index) => `older-${index}`);
    for (const sessionId of older) {
      recordMiniGameInviteResolution({ sessionId, choice: 'later', gameType: 'soccer', label: 'Later',
        anchorMessageId: inviteLine.id, prompt: { ...prompt, sessionId }, settled: true });
    }
    const ids = () => getMiniGameInviteResolutionsForTests().map(item => item.sessionId);
    const { unmount } = render(<HostHarness hostTakesChoice={false} />);
    for (let attempt = 0; attempt < 3; attempt += 1) {
      fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
      act(() => { vi.advanceTimersByTime(16); });
    }
    expect(ids()).toEqual(older);
    unmount();
    // A choice the host takes is the 21st record: the oldest one goes.
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    act(() => { vi.advanceTimersByTime(16); });
    expect(ids()).toEqual([...older.slice(1), 'invite-test']);
  });

  it('anchors on a message that is still on screen: after a cleared screen the card just goes away', () => {
    restoreMotion = mockReducedMotion(true);
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Clear screen' }));
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    act(() => { vi.advanceTimersByTime(16); });
    expect(document.body.querySelector('.mini-game-invite-row')).toBeNull();
    expect(getMiniGameInviteResolutionsForTests()).toHaveLength(0);
    // A message arriving later does not pick up a trace pinned to the bottom.
    fireEvent.click(screen.getByTestId('add-message'));
    expect(document.body.querySelector('.mini-game-invite-row')).toBeNull();
  });

  it('leaves no trace for an invitation answered in an empty chat', () => {
    restoreMotion = mockReducedMotion(true);
    render(<HostHarness initialMessages={[]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Later' }));
    fireEvent.click(screen.getByTestId('add-message'));
    expect(document.body.querySelector('.mini-game-invite-row')).toBeNull();
    expect(getMiniGameInviteResolutionsForTests()).toHaveLength(0);
  });

  it.each([
    ['react-chat-window:messages-cleared', undefined],
    ['react-chat-window:set-messages', undefined],
    ['react-chat-window:messages-replaced', { conversationReset: true }],
  ] as const)('drops every trace when the host starts a new conversation (%s)', (type, detail) => {
    restoreMotion = mockReducedMotion(true);
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    act(() => { vi.advanceTimersByTime(16); });
    expect(inviteRow()).not.toBeNull();
    act(() => { window.dispatchEvent(new CustomEvent(type, { detail })); });
    expect(getMiniGameInviteResolutionsForTests()).toHaveLength(0);
    expect(inviteRow()).toBeNull();
  });

  it('keeps the traces through a history restore that keeps the conversation', () => {
    restoreMotion = mockReducedMotion(true);
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    act(() => { vi.advanceTimersByTime(16); });
    act(() => {
      window.dispatchEvent(new CustomEvent('react-chat-window:messages-replaced', {
        detail: { conversationReset: false, historyRestore: true },
      }));
    });
    expect(inviteRow()).not.toBeNull();
  });

  it('brings the live card back and drops the line when the host rolls the prompt back', () => {
    restoreMotion = mockReducedMotion(true);
    render(<HostHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Play now' }));
    expect(document.body.querySelector('.mini-game-invite-resolved')).not.toBeNull();
    fireEvent.click(screen.getByTestId('restore-prompt'));
    expect(document.body.querySelector('.mini-game-invite-resolved')).toBeNull();
    expect(screen.getByRole('button', { name: 'Play now' })).toBeEnabled();
  });
});
