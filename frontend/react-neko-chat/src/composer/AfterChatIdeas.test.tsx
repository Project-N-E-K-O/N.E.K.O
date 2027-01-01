import { act, fireEvent, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { afterChat, mount, practice, unmount } from '../export';
import type { ChatWindowProps } from '../App';
import { chatWindowNonMessagePropsSchema } from '../message-schema';
import { treatDispatchedEventsAsUserInput } from '../compact/compactPointerGuard';

const offer: Parameters<typeof afterChat.show>[0] = {
  id: 'visit', day: 13, line: 'Three more seconds?', replies: ['A breather?', '(High five.)'], mode: 'open',
};
const submit = vi.fn(), choice = vi.fn();
const closed = vi.fn();
let root: HTMLElement;
let hit = true;
let pointerBounds = false;
const panel = () => document.querySelector<HTMLElement>('[data-yui15-after]');
const reply = (i: number) => document.querySelector<HTMLButtonElement>(`[data-yui15-reply="${i}"]`);
const input = () => root.querySelector('textarea.composer-input') as HTMLTextAreaElement;
function render(props: ChatWindowProps) {
  act(() => { mount(root, { onComposerSubmit: submit, onChoiceSelect: choice, onGalgameOptionSelect: choice, ...props }); });
}
function show(patch: Partial<typeof offer> = {}) {
  let result!: Promise<boolean>;
  act(() => { result = window.NekoChatWindow!.afterChat.show({ ...offer, ...patch }); });
  return result;
}
function onClose(event: Event) { closed((event as CustomEvent).detail); }

beforeEach(() => {
  hit = true;
  vi.clearAllMocks();
  document.body.innerHTML = '<div id="react-chat-window-overlay"><div id="react-chat-window-root"></div></div>';
  root = document.getElementById('react-chat-window-root')!;
  window.addEventListener('neko:yui15-after-close', onClose);
  window.addEventListener('neko:yui15-story-mounted', receipt);
  const rect = HTMLElement.prototype.getBoundingClientRect;
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this.matches('[data-yui15-toggle], [data-yui15-reply], .composer-input, .compact-chat-capsule-button') ||
        (pointerBounds && this.matches('.compact-chat-choice-anchor'))) {
      return new DOMRect(this.matches('.composer-input, .compact-chat-capsule-button') ? 260 : 10, 10, 180, 38);
    }
    return rect.call(this);
  });
  Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: (x: number) => {
    if (!hit) return null;
    if (x > 200) return root.querySelector('.composer-input, .compact-chat-capsule-button');
    return reply(0) ?? document.querySelector('[data-yui15-toggle]');
  } });
});
afterEach(() => {
  act(() => { afterChat.close(offer.id); unmount(root); });
  window.removeEventListener('neko:yui15-after-close', onClose);
  window.removeEventListener('neko:yui15-story-mounted', receipt);
  document.body.replaceChildren();
  Reflect.deleteProperty(document, 'elementFromPoint');
  vi.restoreAllMocks();
});

const mounted = vi.fn();
function receipt(event: Event) { mounted((event as CustomEvent).detail); }
const sessionId = 'icebreaker-yui15-visit';
type StoryNode = NonNullable<NonNullable<ChatWindowProps['choicePrompt']>['story']>['node'];
function storyPrompt(node: StoryNode = 'root', mode: typeof offer.mode = 'open') {
  return {
    source: 'new_user_icebreaker' as const, sessionId,
    story: { day: 13, node, mode, line: offer.line },
    options: offer.replies.map((label, i) => ({ choice: i ? 'B' : 'A', label, sessionId, storyNode: node })),
  };
}

const escape = (target: HTMLElement | Window) => fireEvent.keyDown(target, { key: 'Escape', code: 'Escape' });
const speech = () => root.querySelector<HTMLElement>('.compact-chat-speech')!;
const speechText = () => speech().querySelector<HTMLElement>('.compact-chat-capsule-text')!;
const storySlot = () => document.querySelector<HTMLElement>('.composer-choice-slot[data-story-node][data-yui15-after]');

function expectNativeOptions(node: StoryNode) {
  const slot = storySlot()!;
  expect(slot).toBe(panel());
  expect(slot).toHaveAttribute('data-yui15-after', sessionId);
  expect(slot).toHaveAttribute('data-story-node', node);
  expect(slot).toHaveAttribute('data-choice-source', 'new_user_icebreaker');
  expect(slot).not.toHaveAttribute('data-mode');
  expect(document.querySelector('.after-chat-heading, .after-chat-ideas, [data-yui15-toggle], [data-yui15-dismiss]')).toBeNull();
  expect(slot.querySelectorAll('button')).toHaveLength(2);
  expect(document.querySelectorAll('.composer-choice-option')).toHaveLength(2);
  for (const [i, label] of offer.replies.entries()) {
    const button = reply(i)!;
    expect(slot).toContainElement(button);
    expect(button).toHaveClass('composer-galgame-option', 'composer-choice-option');
    expect(button).toBeEnabled();
    expect(button.querySelector('.composer-choice-option-text')).toHaveTextContent(label);
  }
}

function expectSpeech(line: string) {
  // The native stream has its own aria-hidden wrap for expanded speech.
  // Count live surfaces instead of counting that internal copy as a caption.
  expect(root.querySelectorAll('.compact-chat-speech')).toHaveLength(1);
  expect(root.querySelectorAll('.compact-chat-capsule-text')).toHaveLength(1);
  expect(speech()).toHaveAttribute('data-speech-content', 'text');
  expect(speechText().textContent).toBe(line);
  expect(document.querySelector('.after-chat-heading, .after-chat-ideas')).toBeNull();
  expect(panel()?.textContent || '').not.toContain(line);
}

function endingPrompt() {
  const previous = storyPrompt('AB');
  return { ...previous, seatStage: 'waiting' as const,
    story: { ...previous.story, ending: true, line: 'That last second was for you.' }, options: [] };
}

describe.each(['compact', 'full'] as const)('native story in %s', mode => {
  const base: ChatWindowProps = { chatSurfaceMode: mode, compactChatState: 'input' };
  const answered = (node: StoryNode, ok = true) => waitFor(() =>
    expect(mounted).toHaveBeenCalledWith({ sessionId, storyNode: node, ok }));

  it('probes a usable composer without showing, focusing or reserving a panel', async () => {
    render(base);
    const focus = document.activeElement;
    expect(await show({ probeOnly: true })).toBe(true);
    expect(document.activeElement).toBe(focus);
    expect(panel()).toBeNull();
    expect(closed).not.toHaveBeenCalled();
    hit = false;
    expect(await show({ probeOnly: true })).toBe(false);
    hit = true;
    render({ ...base, composerDisabled: true });
    expect(await show({ probeOnly: true })).toBe(false);
    render({ ...base, choicePrompt: { source: 'mini_game_invite', options: [{ choice: 'decline', label: 'No' }] } });
    expect(await show({ probeOnly: true })).toBe(false);
    render(base);
    expect(await show()).toBe(true);
    expect(await show({ probeOnly: true })).toBe(false);
  });

  it.each(['fold', 'one', 'open'] as const)('renders the original two choices even for %s metadata', async initial => {
    const prompt = storyPrompt('root', initial);
    render({ ...base, choicePrompt: {
      source: prompt.source, sessionId: 'icebreaker-ordinary',
      options: prompt.options.map(({ choice, label }) => ({ choice, label })),
    } });
    const original = document.querySelector('.composer-choice-slot')!.cloneNode(true);
    render({ ...base, choicePrompt: prompt });
    await answered('root');
    expectNativeOptions('root');
    const story = storySlot()!.cloneNode(true) as HTMLElement;
    // Only the additional routing attributes distinguish the story markup.
    story.removeAttribute('data-yui15-after');
    story.removeAttribute('data-story-node');
    story.removeAttribute('data-story-turn');
    for (const button of story.querySelectorAll('[data-yui15-reply]')) button.removeAttribute('data-yui15-reply');
    expect(story.isEqualNode(original)).toBe(true);
    fireEvent.click(reply(1)!);
    expect(choice).toHaveBeenCalledExactlyOnceWith(prompt.options[1], prompt.source);
    expect(input()).toHaveValue('');
    expect(submit).not.toHaveBeenCalled();
    const next = storyPrompt('B', 'fold');
    render({ ...base, choicePrompt: next });
    await answered('B');
    expectNativeOptions('B');
    render({ ...base, choicePrompt: { ...next } });
    expect(mounted).toHaveBeenCalledTimes(2);
    act(() => afterChat.close(sessionId));
    escape(window);
    expect(choice).toHaveBeenLastCalledWith({ choice: 'dismiss', label: 'Close', sessionId, storyNode: 'B' }, prompt.source);
    expect(closed).not.toHaveBeenCalled();
    expect(input()).toHaveValue('');
  });

  it('rejects a pre-existing draft or active composition once without changing it', async () => {
    render(base);
    const field = input();
    fireEvent.compositionStart(field);
    expect(await show({ probeOnly: true })).toBe(false);
    render({ ...base, choicePrompt: storyPrompt() });
    await answered('root', false);
    fireEvent.compositionEnd(field);
    fireEvent.change(field, { target: { value: 'existing' } });
    expect(input()).toHaveValue('existing');
    expect(panel()).toBeNull();
    expect(mounted).toHaveBeenCalledTimes(1);
    render(base);
    expect(await show({ probeOnly: true })).toBe(false);
    render({ ...base, choicePrompt: storyPrompt() });
    await waitFor(() => expect(mounted).toHaveBeenCalledTimes(2));
    expect(mounted).toHaveBeenLastCalledWith({ sessionId, storyNode: 'root', ok: false });
    expect(panel()).toBeNull();
    expect(field).toHaveValue('existing');
    expect(submit).not.toHaveBeenCalled();
  });

  it('keeps the story while typing and tags only the explicit submission', async () => {
    const prompt = storyPrompt();
    render({ ...base, choicePrompt: prompt });
    await answered('root');
    const field = input();
    fireEvent.compositionStart(field);
    fireEvent.change(field, { target: { value: 'my reply' } });
    fireEvent.compositionEnd(field);
    expect(panel()).toBeVisible();
    expect(choice).not.toHaveBeenCalled();
    expect(submit).not.toHaveBeenCalled();
    fireEvent.keyDown(field, { key: 'Enter', code: 'Enter' });
    fireEvent.keyUp(field, { key: 'Enter', code: 'Enter' });
    await waitFor(() => expect(submit).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ text: 'my reply', sessionId, storyNode: 'root' })));
    render(base);
    render({ ...base, choicePrompt: storyPrompt('A') });
    await answered('A');
    expect(panel()).toHaveAttribute('data-story-node', 'A');
  });

  it('allows a new draft to survive a turn change in the same session', async () => {
    render({ ...base, choicePrompt: storyPrompt() });
    await answered('root');
    fireEvent.change(input(), { target: { value: 'unfinished' } });
    render(base);
    render({ ...base, choicePrompt: storyPrompt('A') });
    await answered('A');
    escape(input());
    expect(input()).toHaveValue('unfinished');
    expect(choice).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ choice: 'dismiss' }), 'new_user_icebreaker');
    expect(submit).not.toHaveBeenCalled();
  });

  it('reopens the same pair with a new receipt and Escape identity on turn changes', async () => {
    const rootPrompt = storyPrompt('root', 'one');
    const withTurn = (turn: number) => ({ ...base,
      choicePrompt: { ...rootPrompt, story: { ...rootPrompt.story, turn } } });
    render(withTurn(1));
    await waitFor(() => expect(mounted).toHaveBeenCalledExactlyOnceWith(
      { sessionId, storyNode: 'root', turn: 1, ok: true }));
    expectNativeOptions('root');
    fireEvent.click(reply(1)!);
    expect(choice).toHaveBeenCalledExactlyOnceWith(
      { ...rootPrompt.options[1], storyTurn: 1 }, rootPrompt.source);
    render(withTurn(2));
    await waitFor(() => expect(mounted).toHaveBeenLastCalledWith(
      { sessionId, storyNode: 'root', turn: 2, ok: true }));
    expect(panel()).toHaveAttribute('data-story-turn', '2');
    expectNativeOptions('root');
    render(withTurn(2));
    expect(mounted).toHaveBeenCalledTimes(2);
    escape(input());
    expect(choice).toHaveBeenLastCalledWith(
      { choice: 'dismiss', label: 'Close', sessionId, storyNode: 'root', storyTurn: 2 }, rootPrompt.source);
  });

  it('carries the visible story turn on a typed reply and on an ending handoff', async () => {
    const question = storyPrompt('AB');
    render({ ...base, choicePrompt: { ...question, story: { ...question.story, turn: 3 } } });
    await waitFor(() => expect(mounted).toHaveBeenCalledExactlyOnceWith(
      { sessionId, storyNode: 'AB', turn: 3, ok: true }));
    const send = (text: string) => {
      fireEvent.change(input(), { target: { value: text } });
      fireEvent.keyDown(input(), { key: 'Enter', code: 'Enter' });
      fireEvent.keyUp(input(), { key: 'Enter', code: 'Enter' });
    };
    send('different answer');
    expect(submit).toHaveBeenCalledExactlyOnceWith({
      text: 'different answer', submitMethod: 'enter', sessionId, storyNode: 'AB', storyTurn: 3,
    });
    await act(async () => new Promise(resolve => window.requestAnimationFrame(() => resolve(undefined))));
    const end = endingPrompt();
    render({ ...base, choicePrompt: { ...end, story: { ...end.story, turn: 4 } } });
    expect(panel()).toBeNull();
    send('keep this');
    expect(submit).toHaveBeenLastCalledWith({
      text: 'keep this', submitMethod: 'enter', sessionId, storyNode: 'AB', storyTurn: 4, storyEnding: true,
    });
    expect(input()).toHaveValue('keep this');
    expect(mounted).toHaveBeenCalledTimes(1);
  });

  it('does not report a replaced turn and reports a rejected new one with the correct number', async () => {
    const prompt = storyPrompt();
    const visit = (turn: number) => ({ ...base,
      choicePrompt: { ...prompt, story: { ...prompt.story, turn } } });
    render(visit(1));
    render({ ...visit(2), composerDisabled: true });
    await waitFor(() => expect(mounted).toHaveBeenCalledExactlyOnceWith(
      { sessionId, storyNode: 'root', turn: 2, ok: false }));
    expect(panel()).toBeNull();
    render(visit(3));
    await waitFor(() => expect(mounted).toHaveBeenLastCalledWith(
      { sessionId, storyNode: 'root', turn: 3, ok: true }));
    expect(mounted).toHaveBeenCalledTimes(2);
  });

  it('clears the choices on the ending and still lets Escape leave the story', async () => {
    const question = storyPrompt('AB');
    render({ ...base, choicePrompt: question });
    await answered('AB');
    const end = endingPrompt();
    render({ ...base, choicePrompt: end, messages: [{
      id: 'ending-13', role: 'assistant', author: 'Yui', time: '18:00', createdAt: 1, status: 'sent',
      blocks: [{ type: 'text', text: end.story.line }],
    }] });
    expect(panel()).toBeNull();
    expect(document.querySelector('.composer-choice-slot, .after-chat-heading, [data-yui15-reply], [data-yui15-dismiss]')).toBeNull();
    if (mode === 'compact') {
      expectSpeech(end.story.line);
    } else {
      expect(root.querySelector('.compact-chat-speech')).toBeNull();
      expect(root.querySelector('.message-list')).toHaveTextContent(end.story.line);
      expect(root.textContent?.split(end.story.line)).toHaveLength(2);
    }
    expect(mounted).toHaveBeenCalledTimes(1);
    expect(input()).not.toBeDisabled();
    escape(window);
    expect(choice).toHaveBeenCalledExactlyOnceWith(
      { choice: 'dismiss', label: 'Close', sessionId, storyNode: 'AB' }, question.source);
    render(base);
    escape(window);
    expect(choice).toHaveBeenCalledTimes(1);
    expect(submit).not.toHaveBeenCalled();
  });

  it('keeps a typed ending reply intact until a second explicit ordinary Enter', async () => {
    render({ ...base, choicePrompt: endingPrompt() });
    const field = input();
    const enter = () => {
      fireEvent.keyDown(field, { key: 'Enter', code: 'Enter' });
      fireEvent.keyUp(field, { key: 'Enter', code: 'Enter' });
    };
    act(() => field.focus());
    fireEvent.change(field, { target: { value: '  my draft  ' } });
    expect(panel()).toBeNull();
    enter();
    expect(submit).toHaveBeenCalledExactlyOnceWith({
      text: 'my draft', submitMethod: 'enter', sessionId, storyNode: 'AB', storyEnding: true,
    });
    render(base);
    await act(async () => new Promise(resolve => window.requestAnimationFrame(() => resolve(undefined))));
    expect(panel()).toBeNull();
    expect(field).toHaveFocus();
    expect(field).toHaveValue('  my draft  ');
    expect(mounted).not.toHaveBeenCalled();
    expect(choice).not.toHaveBeenCalled();
    enter();
    expect(submit).toHaveBeenCalledTimes(2);
    expect(submit).toHaveBeenLastCalledWith({ text: 'my draft', submitMethod: 'enter' });
    expect(input()).toHaveValue('');
  });

  it.each([false, true])('leaves Escape to the IME before exiting (ending %s)', async ending => {
    render({ ...base, choicePrompt: ending ? endingPrompt() : storyPrompt() });
    if (!ending) await answered('root');
    const field = input();
    act(() => field.focus());
    fireEvent.compositionStart(field);
    fireEvent.input(field, { target: { value: 'ni' }, inputType: 'insertCompositionText', isComposing: true });
    expect(fireEvent.keyDown(field, { key: 'Escape', code: 'Escape', isComposing: true, keyCode: 229 })).toBe(true);
    expect(choice).not.toHaveBeenCalled();
    expect(input()).toBe(field);
    fireEvent.compositionEnd(field);
    fireEvent.input(field, { target: { value: '你' }, inputType: 'insertText' });
    escape(field);
    expect(choice).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ choice: 'dismiss', storyNode: ending ? 'AB' : 'root', sessionId }), 'new_user_icebreaker');
    render(base);
    expect(input()).toBe(field);
    expect(input()).toHaveValue('你');
    expect(submit).not.toHaveBeenCalled();
  });

  it('preserves an empty opening, with no extra heading or legacy hint', async () => {
    const prompt = storyPrompt();
    prompt.story.line = '';
    render({ ...base, choicePrompt: prompt });
    await answered('root');
    expectNativeOptions('root');
    expect(document.querySelectorAll('.composer-choice-options')).toHaveLength(1);
    expect(input()).toHaveValue('');
  });

  it('does not acknowledge an obscured panel and withdraws it after the deadline', async () => {
    hit = false;
    render({ ...base, choicePrompt: storyPrompt() });
    expect(mounted).not.toHaveBeenCalled();
    await waitFor(() => expect(mounted).toHaveBeenCalledExactlyOnceWith(
      { sessionId, storyNode: 'root', ok: false }), { timeout: 2300 });
    expect(panel()).toBeNull();
    expect(choice).not.toHaveBeenCalled();
  });
});

it.each([
  ['space below', 300, undefined, 'below'],
  ['near the bottom', 704, undefined, 'above'],
  ['desktop override', 300, 'above', 'above'],
] as const)('keeps the compact story inert until it is anchored: %s', async (_, top, forced, side) => {
  const desk = window as typeof window & { __nekoDesktopCompactLayout?: unknown };
  const saved = desk.__nekoDesktopCompactLayout;
  const base = { chatSurfaceMode: 'compact', compactChatState: 'default' } as const;
  const advance = async () => act(async () => { await vi.advanceTimersByTimeAsync(16); });
  vi.useFakeTimers();
  vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
    fn => window.setTimeout(() => fn(performance.now()), 16) as unknown as number,
  );
  vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
  pointerBounds = true;
  try {
    render(base);
    const deskLayout = {
      surface: { left: 745, top, width: 430, height: 54 },
      workArea: { y: 0, height: 768 },
      windowBounds: { y: 0, height: 768 },
      compactChoicePlacement: forced,
    };
    desk.__nekoDesktopCompactLayout = deskLayout;
    const prompt = storyPrompt('root', 'fold');
    render({ ...base, choicePrompt: prompt });
    const layer = panel()!.closest<HTMLElement>('.compact-chat-choice-anchor')!;
    expect(layer).toHaveAttribute('inert');
    expect(mounted).not.toHaveBeenCalled();
    await advance();
    expect(layer).toHaveAttribute('data-compact-choice-placement', side);
    expect(layer).not.toHaveAttribute('inert');
    expect(layer.style.getPropertyValue('--compact-choice-surface-left')).toBe('745px');
    await advance();
    expect(mounted).toHaveBeenCalledExactlyOnceWith({ sessionId, storyNode: 'root', ok: true });
    // A rerender of this pair must not restart the entry transition.
    render({ ...base, choicePrompt: { ...prompt } });
    expectNativeOptions('root');
    expect(layer).not.toHaveAttribute('inert');
    expect(reply(1)).not.toBeNull();
    // A new question gets a fresh anchor even when its node is reused.
    render({ ...base, choicePrompt: { ...prompt, story: { ...prompt.story, turn: 2 } } });
    expect(layer).toHaveAttribute('inert');
    const moved = { ...deskLayout, surface: { ...deskLayout.surface, left: 950 }, compactChoicePlacement: 'below' };
    desk.__nekoDesktopCompactLayout = moved;
    fireEvent(window, new CustomEvent('neko:desktop-compact-layout-change', { detail: moved }));
    expect(layer).not.toHaveAttribute('inert');
    expect(layer.style.getPropertyValue('--compact-choice-surface-left')).toBe('950px');
    expect(layer).toHaveAttribute('data-compact-choice-placement', 'below');
    await advance();
    expect(mounted).toHaveBeenCalledTimes(2);
    render({ ...base, choicePrompt: endingPrompt() });
    expect(panel()).toBeNull();
    expect(layer).toHaveAttribute('data-choice-layer-open', 'false');
    await advance();
    expect(layer).not.toHaveAttribute('inert');
    expectSpeech(endingPrompt().story.line);
    expect(mounted).toHaveBeenCalledTimes(2);
    render({ ...base, choicePrompt: { source: 'new_user_icebreaker', options: [{ choice: 'A', label: 'Original' }] } });
    expect(layer).not.toHaveAttribute('inert');
  } finally {
    if (saved === undefined) delete desk.__nekoDesktopCompactLayout;
    else desk.__nekoDesktopCompactLayout = saved;
    pointerBounds = false;
    vi.useRealTimers();
  }
});

it.each([0, 1])('distinguishes a settled story press from the old release at position %i', async index => {
  vi.useFakeTimers();
  pointerBounds = true;
  treatDispatchedEventsAsUserInput(true);
  vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
    fn => window.setTimeout(() => fn(performance.now()), 16) as unknown as number,
  );
  vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
  const advance = async (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const base = { chatSurfaceMode: 'compact', compactChatState: 'input' } as const;
  const mouse = { clientX: 75, clientY: 20, button: 0, pointerType: 'mouse' };
  const target = () => reply(index)!.querySelector('span')!;
  try {
    const nodes = index ? ['root', 'B', 'BB'] as const : ['root', 'A', 'AA'] as const;
    for (const [i, node] of nodes.entries()) {
      const prompt = storyPrompt(node);
      render({ ...base, choicePrompt: prompt });
      // Commit the first placement before replaying input against the
      // visible layer. One large act would batch the render until the end.
      await advance(16);
      if (i) {
        await advance(84);
        expect(fireEvent.pointerDown(target(), mouse)).toBe(false);
        await advance(1800);
        fireEvent.pointerUp(target(), mouse);
        expect(fireEvent.click(target(), mouse)).toBe(false);
        expect(choice).toHaveBeenCalledTimes(i);
      } else {
        await advance(1184);
        fireEvent.pointerMove(target(), mouse);
      }
      expect(fireEvent.pointerDown(target(), mouse)).toBe(true);
      fireEvent.pointerUp(target(), mouse);
      fireEvent.click(target(), mouse);
      expect(choice).toHaveBeenLastCalledWith(prompt.options[index], 'new_user_icebreaker');
      expect(choice).toHaveBeenCalledTimes(i + 1);
      render(base);
      await advance(1000);
    }
    expect(mounted).toHaveBeenCalledTimes(3);
    expect(submit).not.toHaveBeenCalled();
  } finally {
    pointerBounds = false;
    treatDispatchedEventsAsUserInput(false);
    vi.useRealTimers();
  }
});

it('shows the ending immediately as ordinary compact speech, without options, loading dots or a second receipt', () => {
  const end = endingPrompt();
  render({ chatSurfaceMode: 'compact', compactChatState: 'default', choicePrompt: end });
  expect(panel()).toBeNull();
  expect(document.querySelector('.composer-choice-option, [data-yui15-toggle], [data-yui15-dismiss]')).toBeNull();
  expectSpeech(end.story.line);
  expect(speech()).toHaveAttribute('data-speech-position', 'inline');
  expect(root.querySelector('.compact-chat-capsule-button')).not.toBeDisabled();
  expect(input()).toBeNull();
  expect(mounted).not.toHaveBeenCalled();
  escape(window);
  expect(choice).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ choice: 'dismiss', storyNode: 'AB', sessionId }), 'new_user_icebreaker');
});

it.each([false, true])('moves the same compact speech above a real draft (ending %s)', async ending => {
  const prompt = ending ? endingPrompt() : storyPrompt();
  const base = { chatSurfaceMode: 'compact', compactChatState: 'input', choicePrompt: prompt } as const;
  render(base);
  if (!ending) await waitFor(() => expect(mounted).toHaveBeenCalledExactlyOnceWith({ sessionId, storyNode: 'root', ok: true }));
  const stream = speech();
  expectSpeech(prompt.story.line);
  expect(stream).toHaveAttribute('data-speech-position', 'inline');
  const field = input();
  act(() => field.focus());
  fireEvent.change(field, { target: { value: 'I would say…' } });
  await waitFor(() => expect(stream).toHaveAttribute('data-speech-position', 'ticker'));
  expect(speech()).toBe(stream);
  expectSpeech(prompt.story.line);
  if (ending) expect(panel()).toBeNull();
  else expectNativeOptions('root');
  expect(field).toHaveFocus();
  expect(field).toHaveValue('I would say…');
  expect(submit).not.toHaveBeenCalled();
  expect(choice).not.toHaveBeenCalled();
});

it.each([13, 15])('reuses the on-stage opening in the full chat once, only while needed on day %i', async day => {
  const prompt = storyPrompt('root', 'fold');
  const base = { chatSurfaceMode: 'full' as const, assistantName: 'Yui' };
  const opening = { ...prompt, story: { ...prompt.story, day, turn: 1 } };
  const avatar = 'data:image/png;base64,AA==';
  vi.stubGlobal('appChatAvatar', { getCurrentAvatarDataUrl: () => avatar });
  render({ ...base, choicePrompt: opening });
  await waitFor(() => expect(mounted).toHaveBeenCalledOnce());
  const bubbles = () => root.querySelectorAll('.message-list .message-bubble-assistant');
  expect(bubbles()).toHaveLength(1);
  expect(bubbles()[0]).toHaveTextContent(offer.line);
  expect(root.querySelector('.message-list .avatar-image')).toHaveAttribute('src', avatar);
  vi.unstubAllGlobals();
  expect(storySlot()).not.toHaveTextContent(offer.line);
  render({ ...base, choicePrompt: opening, messages: [{
    id: 'last', role: 'assistant', author: 'Yui', time: '18:00',
    blocks: [{ type: 'text', text: offer.line }],
  }] });
  expect(bubbles()).toHaveLength(1);
  render({ ...base, choicePrompt: { ...opening, story: { ...opening.story, turn: 2 } } });
  expect(bubbles()).toHaveLength(0);
  render(base);
  expect(bubbles()).toHaveLength(0);
  expect(submit).not.toHaveBeenCalled();
});

it('allows empty choices only for an identified story ending', () => {
  const end = endingPrompt();
  const valid = (choicePrompt: unknown) => chatWindowNonMessagePropsSchema.safeParse({ choicePrompt }).success;
  expect(valid(end)).toBe(true);
  expect(valid({ ...end, story: { ...end.story, turn: 4 } })).toBe(true);
  for (const turn of [0, -1, 1.5, '2']) {
    expect(valid({ ...end, story: { ...end.story, turn } })).toBe(false);
  }
  expect(valid({ ...end, sessionId: 'icebreaker-other' })).toBe(false);
  expect(valid({ ...end, seatStage: 'question' })).toBe(false);
  expect(valid({ ...end, source: 'mini_game_invite' })).toBe(false);
  expect(valid({ ...end, story: { ...end.story, line: '' } })).toBe(false);
  expect(valid({ ...end, story: undefined })).toBe(false);
  expect(valid({ ...end, options: storyPrompt().options })).toBe(false);
});

it('uses a single native compact stream when the host caption matches the question', async () => {
  const base: ChatWindowProps = { chatSurfaceMode: 'compact', compactChatState: 'default' };
  render(base);
  const turnId = 'assistant-turn';
  fireEvent(window, new CustomEvent('neko-compact-caption-update', {
    detail: { turnId, segmentId: turnId + ':1', text: offer.line },
  }));
  render({ ...base, choicePrompt: storyPrompt() });
  await waitFor(() => expect(mounted).toHaveBeenCalledExactlyOnceWith({ sessionId, storyNode: 'root', ok: true }));
  expectSpeech(offer.line);
  expectNativeOptions('root');
  const next = storyPrompt('A');
  next.story.line = 'Is that your last second?';
  render({ ...base, choicePrompt: next });
  await waitFor(() => expect(mounted).toHaveBeenCalledWith({ sessionId, storyNode: 'A', ok: true }));
  expectSpeech(next.story.line);
  expect(speechText()).not.toHaveTextContent(offer.line);
  expectNativeOptions('A');
});

it('probes the normal capsule and leaves it in place for direct story choices', async () => {
  const base = { chatSurfaceMode: 'compact', compactChatState: 'default' } as const;
  render(base);
  expect(input()).toBeNull();
  expect(await show({ probeOnly: true })).toBe(true);
  render({ ...base, choicePrompt: storyPrompt() });
  await waitFor(() => expect(mounted).toHaveBeenCalledWith({ sessionId, storyNode: 'root', ok: true }));
  fireEvent.click(reply(0)!);
  expect(input()).toBeNull();
  expect(choice).toHaveBeenCalledExactlyOnceWith(storyPrompt().options[0], 'new_user_icebreaker');
  expect(submit).not.toHaveBeenCalled();
});

describe.each(['compact', 'full'] as const)('editable after-chat ideas in %s', mode => {
  const base: ChatWindowProps = { chatSurfaceMode: mode, compactChatState: 'input' };
  it('only fills and focuses the real composer, leaving send to the user', async () => {
    render(base);
    const original = input();
    expect(await show()).toBe(true);
    expect(panel()).toHaveTextContent(offer.line);
    expect(panel()?.closest('[data-choice-layer-open]')).toHaveAttribute('data-choice-layer-open', 'true');
    if (mode === 'compact') {
      expect(panel()?.closest('.compact-chat-choice-anchor')).toHaveAttribute('data-compact-geometry-item', 'choice');
      expect(reply(1)).toHaveClass('composer-galgame-option');
    }
    fireEvent.click(reply(1)!);
    expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'picked' });
    expect(panel()).toBeNull();
    expect(input()).toBe(original);
    expect(input()).toHaveValue(offer.replies[1]);
    expect(input()).toHaveFocus();
    expect(submit).not.toHaveBeenCalled();
    expect(choice).not.toHaveBeenCalled();
    fireEvent.change(input(), { target: { value: 'Changed by me' } });
    fireEvent.click(root.querySelector('.send-button-circle[type=submit]')!);
    expect(submit).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ text: 'Changed by me' }));
  });

  it.each(['one', 'fold'] as const)('expands %s without extra text or submission', async initial => {
    render(base);
    expect(await show({ mode: initial, line: '' })).toBe(true);
    expect(panel()!.querySelectorAll('[data-yui15-reply]')).toHaveLength(initial === 'one' ? 1 : 0);
    expect(panel()!.querySelector('.after-chat-heading > span')).toBeNull();
    fireEvent.click(panel()!.querySelector('[data-yui15-toggle]')!);
    expect(reply(1)).toHaveTextContent(offer.replies[1]);
    fireEvent.click(panel()!.querySelector('[data-yui15-dismiss]')!);
    expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'dismissed' });
    expect(input()).toHaveValue('');
    expect(submit).not.toHaveBeenCalled();
  });

  it('keeps the spoken line visible while the ideas are folded', async () => {
    render(base);
    expect(await show({ mode: 'fold' })).toBe(true);
    expect(panel()!.querySelector('.after-chat-heading > span')).toHaveTextContent(offer.line);
    expect(reply(0)).toBeNull();
    const toggle = panel()!.querySelector('[data-yui15-toggle]')!;
    fireEvent.click(toggle);
    expect(reply(1)).toBeVisible();
    fireEvent.click(toggle);
    expect(reply(0)).toBeNull();
    expect(panel()).toHaveTextContent(offer.line);
    expect(closed).not.toHaveBeenCalled();
  });

  it('leaves incoming attachments and an active theater alone', async () => {
    render({ ...base, composerAttachments: [{ id: 'pending', url: 'data:image/png;base64,AA==' }] });
    expect(await show()).toBe(false);
    render({ ...base, composerAttachments: [], theaterPresentation: { active: true, phase: 'awaiting_player' } });
    expect(await show()).toBe(false);
    expect(panel()).toBeNull();
    expect(submit).not.toHaveBeenCalled();
  });

  it('never interrupts IME or a draft and removes itself on the first edit', async () => {
    render(base);
    fireEvent.compositionStart(input());
    expect(await show()).toBe(false);
    fireEvent.compositionEnd(input());
    expect(await show()).toBe(true);
    fireEvent.input(input(), { target: { value: '  ' } });
    expect(input()).toHaveValue('  ');
    expect(panel()).toBeNull();
    expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'edit' });
    expect(await show()).toBe(false);
    fireEvent.change(input(), { target: { value: '' } });
    expect(panel()).toBeNull();
    expect(await show()).toBe(true);
    fireEvent.compositionStart(input());
    expect(panel()).toBeNull();
    expect(closed).toHaveBeenCalledTimes(2);
    expect(submit).not.toHaveBeenCalled();
  });

  it('does not attach an earlier turn to a programmatically restored draft', async () => {
    render(base);
    expect(await show()).toBe(true);
    render({ ...base, rollbackDraft: 'My earlier message', _rollbackKey: 'restore-once' });
    expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'busy' });
    expect(panel()).toBeNull();
    expect(input()).toHaveValue('My earlier message');
    expect(await show()).toBe(false);
    expect(submit).not.toHaveBeenCalled();
  });

  it('lets early IME input finish even when its first edit immediately stops the spoken line', async () => {
    render(base);
    expect(await show()).toBe(true);
    const playback = new AbortController();
    const stop = () => { playback.abort(); afterChat.close(offer.id); };
    window.addEventListener('neko:yui15-after-close', stop, { once: true });
    const field = input();
    fireEvent.compositionStart(field);
    expect(playback.signal.aborted).toBe(true);
    expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'edit' });
    expect(panel()).toBeNull();
    fireEvent.input(field, { target: { value: 'ni' }, inputType: 'insertCompositionText', isComposing: true });
    fireEvent.keyDown(field, { key: 'Enter', isComposing: true, keyCode: 229 });
    fireEvent.compositionEnd(field);
    fireEvent.input(field, { target: { value: '你好' }, inputType: 'insertText' });
    expect(input()).toBe(field);
    expect(field).toHaveValue('你好');
    expect(submit).not.toHaveBeenCalled();
    expect(closed).toHaveBeenCalledTimes(1);
  });

  it('yields to an active prompt, a real option or a locked composer', async () => {
    render(base);
    expect(await show()).toBe(true);
    render({ ...base, choicePrompt: { source: 'new_user_icebreaker', options: [{ choice: 'A', label: 'Real choice' }] } });
    expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'busy' });
    expect(panel()).toBeNull();
    expect(await show()).toBe(false);
    expect(document.querySelector('.composer-choice-option')).toHaveTextContent('Real choice');
    render({ ...base, choicePrompt: null, galgameModeEnabled: true, galgameOptions: [{ label: 'A', text: 'Another' }] });
    expect(await show()).toBe(false);
    render({ ...base, composerDisabled: true });
    expect(await show()).toBe(false);
    expect(choice).not.toHaveBeenCalled();
    expect(submit).not.toHaveBeenCalled();
  });
});

it('retires the previous offer on a compact to full remount', async () => {
  render({ chatSurfaceMode: 'compact', compactChatState: 'input' });
  expect(await show()).toBe(true);
  render({ chatSurfaceMode: 'full', rollbackDraft: 'Recovered', _rollbackKey: 'previous' });
  expect(input()).toHaveValue('Recovered');
  expect(panel()).toBeNull();
  expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'busy' });
  expect(submit).not.toHaveBeenCalled();
});

it('uses the normal capsule transition and waits for the controlled textarea', async () => {
  const activate = vi.fn();
  render({ chatSurfaceMode: 'compact', compactChatState: 'default', onCompactChatStateChange: activate });
  expect(await show()).toBe(true);
  expect(input()).toBeNull();
  fireEvent.click(reply(0)!);
  expect(activate).toHaveBeenCalledWith('input');
  expect(closed).not.toHaveBeenCalled();
  render({ chatSurfaceMode: 'compact', compactChatState: 'input' });
  await waitFor(() => expect(input()).toHaveValue(offer.replies[0]));
  expect(input()).toHaveFocus();
  expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'picked' });
  expect(submit).not.toHaveBeenCalled();
});

it('yields when a rollback arrives with the controlled textarea for a pending pick', async () => {
  render({ chatSurfaceMode: 'compact', compactChatState: 'default', onCompactChatStateChange: vi.fn() });
  expect(await show()).toBe(true);
  fireEvent.click(reply(0)!);
  render({
    chatSurfaceMode: 'compact', compactChatState: 'input',
    rollbackDraft: 'Earlier turn', _rollbackKey: 'during-mount',
  });
  expect(input()).toHaveValue('Earlier turn');
  expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'busy' });
  expect(submit).not.toHaveBeenCalled();
});

it('cancels a pending pick when its host closes before the input is ready', async () => {
  render({ chatSurfaceMode: 'compact', compactChatState: 'default', onCompactChatStateChange: vi.fn() });
  expect(await show()).toBe(true);
  fireEvent.click(reply(1)!);
  act(() => { window.dispatchEvent(new Event('react-chat-window:closed')); });
  render({ chatSurfaceMode: 'compact', compactChatState: 'input' });
  expect(input()).toHaveValue('');
  expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'hidden' });
  expect(submit).not.toHaveBeenCalled();
});

it('requires an actual hit, ignores stale IDs and stops quietly on an external close', async () => {
  render({ chatSurfaceMode: 'compact', compactChatState: 'input' });
  hit = false;
  const pending = show();
  await act(() => new Promise(resolve => window.requestAnimationFrame(() => resolve(undefined))));
  expect(await show({ id: 'another' })).toBe(false);
  act(() => afterChat.close('other'));
  expect(panel()).toBeInTheDocument();
  act(() => afterChat.close(offer.id));
  expect(await pending).toBe(false);
  expect(closed).not.toHaveBeenCalled();
  hit = true;
  expect(await show()).toBe(true);
  act(() => { root.parentElement!.hidden = true; });
  await waitFor(() => expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'hidden' }));
  expect(panel()).toBeNull();
  expect(await show()).toBe(false);
});

it('rejects a malformed offer, a missing host and practice without touching its controls', async () => {
  expect(await show()).toBe(false);
  render({ chatSurfaceMode: 'compact', compactChatState: 'input' });
  expect(await show({ replies: ['hello', ''] })).toBe(false);
  act(() => { practice.open(root, { runId: 'run', stepId: 'send', action: 'send', draft: 'local' }, vi.fn()); });
  expect(await show()).toBe(false);
  expect(input()).toHaveValue('local');
  act(() => practice.close(root, 'run'));
  expect(await show()).toBe(true);
  act(() => unmount(root));
  expect(closed).toHaveBeenCalledExactlyOnceWith({ id: offer.id, reason: 'busy' });
});
