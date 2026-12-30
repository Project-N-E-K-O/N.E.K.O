import { act, fireEvent, render, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createChatStore } from '../chat-store';
import FullChatSurface, { type FullChatSurfaceProps } from '../FullChatSurface';
import { mount, mountWithStore, unmount } from '../mount';

const mountedContainers: HTMLElement[] = [];

function createContainer(): HTMLElement {
  const el = document.createElement('div');
  document.body.appendChild(el);
  mountedContainers.push(el);
  return el;
}

afterEach(() => {
  while (mountedContainers.length > 0) {
    const el = mountedContainers.pop()!;
    act(() => {
      unmount(el);
    });
    el.remove();
  }
  vi.useRealTimers();
});

async function advanceCaptionReveal(steps = 30, stepMs = 150) {
  for (let i = 0; i < steps; i += 1) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(stepMs);
    });
  }
}

describe('#4918 B5: store-isolated compact caption slice', () => {
  it('renders timed candy cues on the first frame without changing ordinary speech or the draft', () => {
    vi.useFakeTimers();
    const container = createContainer();
    const store = createChatStore();
    store.patchSurface({ chatSurfaceMode: 'compact', compactChatState: 'input' });
    act(() => { mountWithStore(container, store); });
    const turnId = 'icebreaker-assistant-42-abcdef';
    const segmentId = turnId + ':yui15-seat';
    const preview = () => container.querySelector('.compact-chat-capsule-text')?.textContent;
    const speech = () => container.querySelector('.compact-chat-speech');
    const input = container.querySelector('textarea.composer-input')!;
    const cue = (text: string) => act(() => { store.setCaption({ turnId, segmentId, text, isEnded: false }); });
    cue('One, two...');
    expect(preview()).toBe('One, two...');
    expect(speech()).toHaveAttribute('data-speech-position', 'inline');
    fireEvent.change(input, { target: { value: 'My own reply' } });
    cue('Two and a half!');
    expect(preview()).toBe('Two and a half!');
    expect(speech()).toHaveAttribute('data-speech-position', 'ticker');
    expect(input).toHaveValue('My own reply');
    act(() => { store.setCaption(null); });
    expect(preview()).not.toContain('Two and a half!');
    act(() => {
      store.setCaption({ turnId: 'icebreaker-assistant-next', segmentId: 'regular', text: 'Ordinary speech', isEnded: false });
    });
    expect(preview()).not.toContain('Ordinary speech');
    expect(input).toHaveValue('My own reply');
  });

  it('lets a fresh recording supersede the outgoing draft fade without cancelling the send stamp', () => {
    vi.useFakeTimers();
    const container = createContainer();
    const store = createChatStore();
    store.patchSurface({ chatSurfaceMode: 'compact', compactChatState: 'input' });
    act(() => { mountWithStore(container, store); });
    const show = (turnId: string, text: string) => act(() => {
      store.setCaption({ turnId, text, segmentId: turnId + ':yui15-seat', isEnded: false });
    });
    show('icebreaker-assistant-first', 'Ready?');
    fireEvent.change(container.querySelector('textarea.composer-input')!, { target: { value: 'Yes' } });
    const button = container.querySelector('.send-button-circle[type=submit]')!;
    fireEvent.click(button);
    const speech = container.querySelector('.compact-chat-speech');
    expect(speech).toHaveAttribute('data-speech-position', 'tickerGone');
    act(() => { store.setCaption(null); });
    show('icebreaker-assistant-next', 'One, two...');
    expect(speech).toHaveAttribute('data-speech-position', 'inline');
    expect(speech).toHaveAttribute('data-speech-content', 'text');
    expect(speech?.querySelector('.compact-chat-capsule-text')).toHaveTextContent('One, two...');
    expect(button).toHaveClass('is-stamping');
  });

  it('isolates compact captions across two simultaneously mounted mountWithStore instances and ignores global caption events', async () => {
    vi.useFakeTimers();
    const containerA = createContainer();
    const containerB = createContainer();
    const storeA = createChatStore();
    const storeB = createChatStore();

    storeA.patchSurface({ chatSurfaceMode: 'compact' });
    storeB.patchSurface({ chatSurfaceMode: 'compact' });

    act(() => {
      mountWithStore(containerA, storeA);
      mountWithStore(containerB, storeB);
    });

    // Updating storeA caption renders only in containerA, never in containerB
    act(() => {
      storeA.setCaption({
        turnId: 'turn-alpha',
        segmentId: 'seg-a-1',
        text: 'Alpha one.',
        isEnded: false,
      });
    });
    await advanceCaptionReveal(25, 150);

    expect(containerA.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('Alpha one.');
    expect(containerB.querySelector('.compact-chat-capsule-text')?.textContent ?? '').not.toContain('Alpha one.');

    // Multi-segment update on storeA accumulates inside containerA while storeB renders its own independent caption
    act(() => {
      storeA.setCaption({
        turnId: 'turn-alpha',
        segmentId: 'seg-a-2',
        text: 'Alpha two.',
        isEnded: false,
      });
      storeB.setCaption({
        turnId: 'turn-beta',
        segmentId: 'seg-b-1',
        text: 'Beta solo.',
        isEnded: false,
      });
    });
    await advanceCaptionReveal(35, 150);

    const textA = containerA.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
    const textB = containerB.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
    expect(textA).toContain('Alpha one.');
    expect(textA).toContain('Alpha two.');
    expect(textA).not.toContain('Beta solo.');
    expect(textB).toContain('Beta solo.');
    expect(textB).not.toContain('Alpha');

    // Stray global window neko-compact-caption-update must NOT leak into either mountWithStore instance
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
        detail: { turnId: 'turn-stray-global', segmentId: 'seg-stray', text: 'Stray global leak!' },
      }));
    });
    await advanceCaptionReveal(25, 150);

    expect(containerA.querySelector('.compact-chat-capsule-text')?.textContent ?? '').not.toContain('Stray global leak!');
    expect(containerB.querySelector('.compact-chat-capsule-text')?.textContent ?? '').not.toContain('Stray global leak!');
    expect(containerA.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('Alpha two.');
    expect(containerB.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('Beta solo.');

    // Clearing storeA clears only containerA while containerB keeps its caption intact
    act(() => {
      storeA.setCaption(null);
    });
    await advanceCaptionReveal(5, 150);

    expect(containerA.querySelector('.compact-chat-capsule-text')?.textContent ?? '').not.toContain('Alpha');
    expect(containerB.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('Beta solo.');

    storeA.dispose();
    storeB.dispose();
  });

  it('isolates turn lifecycle events across sibling mountWithStore instances and ignores global window turn events', async () => {
    vi.useFakeTimers();
    const containerA = createContainer();
    const containerB = createContainer();
    const storeA = createChatStore();
    const storeB = createChatStore();

    storeA.patchSurface({ chatSurfaceMode: 'compact' });
    storeB.patchSurface({ chatSurfaceMode: 'compact' });

    act(() => {
      mountWithStore(containerA, storeA);
      mountWithStore(containerB, storeB);
    });

    act(() => {
      storeA.setTurnLifecycle({ turnId: 'turn-a', acceptStreaming: true, turnEnded: false });
      storeA.setCaption({ turnId: 'turn-a', segmentId: 'seg-a1', text: 'CaptionForA', isEnded: false });
      storeB.setTurnLifecycle({ turnId: 'turn-b', acceptStreaming: true, turnEnded: false });
      storeB.setCaption({ turnId: 'turn-b', segmentId: 'seg-b1', text: 'CaptionForB', isEnded: false });
    });
    await advanceCaptionReveal(25, 150);

    expect(containerA.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('CaptionForA');
    expect(containerB.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('CaptionForB');

    // Global window turn events for turn-a (and storeA's own turn lifecycle transitions)
    // must NEVER install a mismatched streaming gap on storeB or blank CaptionForB.
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId: 'turn-a' } }));
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-ending', { detail: { turnId: 'turn-a' } }));
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-end', { detail: { turnId: 'turn-a' } }));
      storeA.setTurnLifecycle({ turnId: 'turn-a-next', acceptStreaming: false, turnEnded: true });
      storeA.setCaption(null);
    });
    await advanceCaptionReveal(15, 150);

    expect(containerB.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('CaptionForB');
    expect(containerA.querySelector('.compact-chat-capsule-text')?.textContent ?? '').not.toContain('CaptionForA');

    storeA.dispose();
    storeB.dispose();
  });

  it('preserves legacy window neko-compact-caption-update fallback and __replay end flags for legacy mount()', async () => {
    vi.useFakeTimers();
    const container = createContainer();

    act(() => {
      mount(container, {
        chatSurfaceMode: 'compact',
        messages: [
          {
            id: 'legacy-rich-1',
            role: 'assistant',
            author: 'Neko',
            time: '12:00',
            turnId: 'turn-legacy-replay',
            status: 'sent',
            blocks: [
              { type: 'text', text: 'LegacyRichCompanion' },
              { type: 'image', url: 'https://example.com/legacy.png', alt: 'legacy' },
            ],
          },
        ],
      });
    });

    // Normal streaming update (without __replay) stays streaming (isEnded=false), holding priority over rich companion
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
        detail: {
          turnId: 'turn-legacy-replay',
          segmentId: 'seg-1',
          text: 'LegacyStreamingLine',
          isEnded: true,
          isTurnEnded: true,
        },
      }));
    });
    await advanceCaptionReveal(30, 150);

    expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '')
      .toContain('LegacyStreamingLine');

    // Replay event with __replay: true & isEnded/isTurnEnded=true preserves end state so rich companion takes over
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
        detail: {
          turnId: 'turn-legacy-replay',
          segmentId: 'seg-1',
          text: 'LegacyStreamingLine',
          __replay: true,
          isEnded: true,
          isTurnEnded: true,
        },
      }));
    });
    await advanceCaptionReveal(15, 150);

    const afterReplayText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
    expect(afterReplayText).toContain('LegacyRichCompanion');
    expect(afterReplayText).not.toContain('LegacyStreamingLine');
  });

  it('accumulates batched multi-segment updates inside one act() without dropping the first segment', async () => {
    vi.useFakeTimers();
    const container = createContainer();
    const store = createChatStore();
    store.patchSurface({ chatSurfaceMode: 'compact' });

    act(() => {
      mountWithStore(container, store);
    });

    // Two segments pushed synchronously in the same React 18 batch must both survive in store.caption
    act(() => {
      store.setCaption({ turnId: 'turn-batch', segmentId: 'seg-1', text: 'FirstHalf', isEnded: false });
      store.setCaption({ turnId: 'turn-batch', segmentId: 'seg-2', text: 'SecondHalf', isEnded: false });
    });
    expect(store.getSnapshot().caption?.text).toBe('FirstHalf SecondHalf');
    expect(store.getSnapshot().caption?.segments?.length).toBe(2);

    await advanceCaptionReveal(35, 150);
    const captionText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
    expect(captionText).toContain('FirstHalf');
    expect(captionText).toContain('SecondHalf');
    store.dispose();
  });

  it('keeps its own copy of the pauses, whichever way they come in', () => {
    const store = createChatStore();
    const pauses = [{ at: 2, spoken: 10 }];
    const kept = () => store.getSnapshot().caption?.segments?.map((segment) => segment.pauses);
    store.setCaption({ turnId: 't', segmentId: 's1', text: 'one', pauses });
    store.setCaption({ turnId: 't', segmentId: 's2', text: 'two', pauses });
    pauses[0].spoken = 99;
    pauses.push({ at: 3, spoken: 1 });
    expect(kept()).toEqual([[{ at: 2, spoken: 10 }], [{ at: 2, spoken: 10 }]]);
    store.setCaption({ turnId: 't', segments: [{ segmentId: 's1', text: 'one', pauses }] });
    pauses.length = 0;
    expect(kept()).toEqual([[{ at: 2, spoken: 99 }, { at: 3, spoken: 1 }]]);
    const [first] = kept() ?? [];
    expect(Object.isFrozen(first) && Object.isFrozen(first?.[0])).toBe(true);
  });

  it('preserves accumulated multi-segment captions across compact -> full -> compact surface switches', async () => {
    vi.useFakeTimers();
    const container = createContainer();
    const store = createChatStore();
    store.patchSurface({ chatSurfaceMode: 'compact' });

    act(() => {
      mountWithStore(container, store);
    });

    act(() => {
      store.setCaption({ turnId: 'turn-switch', segmentId: 'seg-1', text: 'PartOne', isEnded: false });
    });
    act(() => {
      store.setCaption({ turnId: 'turn-switch', segmentId: 'seg-2', text: 'PartTwo', isEnded: false });
    });
    await advanceCaptionReveal(30, 150);
    expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('PartOne PartTwo');

    // Switch to full (unmounts CompactChatApp) and back to compact
    act(() => {
      store.patchSurface({ chatSurfaceMode: 'full' });
    });
    act(() => {
      store.patchSurface({ chatSurfaceMode: 'compact' });
    });
    await advanceCaptionReveal(30, 150);
    expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('PartOne PartTwo');
    store.dispose();
  });

  it('hands off ended caption to rich companion preview across full -> compact switch only after isTurnEnded=true', async () => {
    vi.useFakeTimers();
    const container = createContainer();
    const store = createChatStore();
    store.patchSurface({ chatSurfaceMode: 'full' });
    store.replaceMessages([
      {
        id: 'rich-msg-1',
        role: 'assistant',
        author: 'Neko',
        time: '12:00',
        turnId: 'turn-rich',
        status: 'sent',
        blocks: [
          { type: 'text', text: 'Look at this card' },
          {
            type: 'image',
            url: 'https://example.com/card.png',
            alt: 'card preview',
          },
        ],
      },
    ]);

    act(() => {
      mountWithStore(container, store);
    });

    // Sentence ended (turn-ending) but turn NOT ended yet -> caption still holds priority for same turn
    act(() => {
      store.setCaption({
        turnId: 'turn-rich',
        segmentId: 'seg-1',
        text: 'SpokenCaptionOnly',
        isEnded: true,
        isTurnEnded: false,
      });
      store.patchSurface({ chatSurfaceMode: 'compact' });
    });
    await advanceCaptionReveal(30, 150);
    expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('SpokenCaptionOnly');

    // Switch back to full, complete the whole turn (isTurnEnded=true), then switch to compact -> rich companion takes over
    act(() => {
      store.patchSurface({ chatSurfaceMode: 'full' });
      store.setCaption({
        turnId: 'turn-rich',
        segmentId: 'seg-1',
        text: 'SpokenCaptionOnly',
        isEnded: true,
        isTurnEnded: true,
      });
    });
    act(() => {
      store.patchSurface({ chatSurfaceMode: 'compact' });
    });
    await advanceCaptionReveal(10, 150);
    const handedOffText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
    expect(handedOffText).toContain('Look at this card');
    expect(handedOffText).not.toContain('SpokenCaptionOnly');
    store.dispose();
  });

  it('clears store.caption and installs store-scoped game-closed lifecycle so compact -> full -> compact never resurrects it', async () => {
    vi.useFakeTimers();
    const container = createContainer();
    const store = createChatStore();
    store.patchSurface({ chatSurfaceMode: 'compact' });

    act(() => {
      mountWithStore(container, store);
    });

    act(() => {
      store.setTurnLifecycle({ turnId: 'turn-game-1', acceptStreaming: true, turnEnded: false });
      store.setCaption({ turnId: 'turn-game-1', segmentId: 'seg-g1', text: 'GameLineTwo', isEnded: false });
    });
    await advanceCaptionReveal(25, 150);
    expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('GameLineTwo');

    // Host clears store.caption and publishes terminal gameClosed lifecycle when the game window closes
    act(() => {
      store.setCaption(null);
      store.setTurnLifecycle({
        turnId: 'game-closed:game-sess-1',
        acceptStreaming: false,
        turnEnded: true,
        gameClosed: true,
      });
    });
    expect(store.getSnapshot().caption).toBeNull();

    act(() => {
      store.patchSurface({ chatSurfaceMode: 'full' });
    });
    act(() => {
      store.patchSurface({ chatSurfaceMode: 'compact' });
    });
    await advanceCaptionReveal(15, 150);
    expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').not.toContain('GameLineTwo');
    store.dispose();
  });

  it('keeps turn-2 caption and streaming bubbles hidden when screen is cleared after store turn-start before first caption arrives', async () => {
    vi.useFakeTimers();
    localStorage.setItem('neko.reactChatWindow.compactExportHistoryOpen', 'true');
    try {
      const container = createContainer();
      const store = createChatStore();
      store.patchSurface({ chatSurfaceMode: 'compact' });
      store.replaceMessages([
        {
          id: 'msg-turn-1',
          role: 'assistant',
          author: 'Neko',
          time: '12:00',
          turnId: 'turn-1',
          status: 'sent',
          blocks: [{ type: 'text', text: 'FirstTurnHistory' }],
        },
      ]);
      store.setCaption({ turnId: 'turn-1', segmentId: 'seg-1', text: 'FirstTurnCaption', isEnded: true, isTurnEnded: true });

      act(() => {
        mountWithStore(container, store);
      });

      // Step 2 & 3 from cloud-pr-review: turn-2 starts on the store and host clears store caption to null
      // while ChatScreenVisibilityProvider tracks turn-2 via storeTurnLifecycle.
      act(() => {
        store.setCaption(null);
        store.setTurnLifecycle({ turnId: 'turn-2', acceptStreaming: true, turnEnded: false });
      });

      // Step 5: User clicks Clear screen BEFORE turn-2's first caption or bubble arrives
      const clearBtn = within(container).getByRole('button', { name: 'Clear screen' });
      act(() => {
        fireEvent.click(clearBtn);
      });

      // Turn-2 caption and streaming bubble arrive later -> both MUST remain hidden!
      act(() => {
        store.setCaption({ turnId: 'turn-2', segmentId: 'seg-2a', text: 'HiddenTurnTwoCaption', isEnded: false });
        store.appendMessage({
          id: 'msg-turn-2',
          role: 'assistant',
          author: 'Neko',
          time: '12:01',
          turnId: 'turn-2',
          status: 'streaming',
          blocks: [{ type: 'text', text: 'HiddenTurnTwoBubble' }],
        });
      });
      await advanceCaptionReveal(25, 150);

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').not.toContain('HiddenTurnTwoCaption');
      expect(container.querySelector('.compact-export-history-scroll')?.textContent ?? '').not.toContain('HiddenTurnTwoBubble');
      store.dispose();
    } finally {
      localStorage.removeItem('neko.reactChatWindow.compactExportHistoryOpen');
    }
  });
});

describe('#4893 C3: FullChatSurface narrowed props contract', () => {
  it('renders with chatSurfaceMode="full" and rejects compact-only props at compile time', () => {
    const validProps: FullChatSurfaceProps = {
      chatSurfaceMode: 'full',
      messages: [],
    };
    const ui = render(<FullChatSurface {...validProps} />);
    expect(ui.container.querySelector('[data-chat-surface-mode="full"]')).not.toBeNull();

    // Compile-time narrowing guards verified by `npm run typecheck`:
    // @ts-expect-error FullChatSurface chatSurfaceMode is narrowed to 'full'
    const invalidMode: FullChatSurfaceProps = { chatSurfaceMode: 'compact' };
    // @ts-expect-error FullChatSurface no longer accepts compact state callback
    const invalidCompactCb: FullChatSurfaceProps = { onCompactChatStateChange: () => {} };
    // @ts-expect-error FullChatSurface no longer accepts unused export callback
    const invalidExportCb: FullChatSurfaceProps = { onExportConversationClick: () => {} };
    expect([invalidMode, invalidCompactCb, invalidExportCb].length).toBe(3);
  });
});
