import { act, render } from '@testing-library/react';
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
