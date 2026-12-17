import { act, fireEvent, render, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createChatStore } from './chat-store';
import FullChatSurface, { type FullChatSurfaceProps } from './FullChatSurface';
import { mount, mountWithStore, unmount } from './mount';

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

  it('preserves legacy window neko-compact-caption-update fallback for legacy mount()', async () => {
    vi.useFakeTimers();
    const container = createContainer();

    act(() => {
      mount(container, { chatSurfaceMode: 'compact', messages: [] });
    });

    act(() => {
      window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
        detail: { turnId: 'turn-legacy-fallback', segmentId: 'seg-1', text: 'Legacy fallback.' },
      }));
    });
    await advanceCaptionReveal(30, 150);

    expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '')
      .toContain('Legacy fallback.');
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

  it('clears store.caption when a mirrored game window closes so compact -> full -> compact never resurrects it', async () => {
    vi.useFakeTimers();
    const container = createContainer();
    const store = createChatStore();
    store.patchSurface({ chatSurfaceMode: 'compact' });

    act(() => {
      mountWithStore(container, store);
    });

    act(() => {
      window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
        detail: { action: 'opened', sessionId: 'game-sess-1', gameType: 'gomoku' },
      }));
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
        detail: {
          turnId: 'turn-game-1',
          meta: { source: 'game_llm', mirror: { session_id: 'game-sess-1' } },
        },
      }));
      store.setCaption({ turnId: 'turn-game-1', segmentId: 'seg-g1', text: 'GameLineTwo', isEnded: false });
    });
    await advanceCaptionReveal(25, 150);
    expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toContain('GameLineTwo');

    // Closing the game window clears store.caption so subsequent remount stays clean
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
        detail: { action: 'closed', sessionId: 'game-sess-1', gameType: 'gomoku' },
      }));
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

  it('keeps turn-2 caption and streaming bubbles hidden when screen is cleared after turn-start before first caption arrives', async () => {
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

      // Step 2 & 3 from cloud-pr-review: neko-assistant-turn-start(turn-2) fires; host clears store caption to null
      // while ChatScreenVisibilityProvider records turn-2 in captionTurnRef.
      act(() => {
        store.setCaption(null);
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: { turnId: 'turn-2' },
        }));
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
