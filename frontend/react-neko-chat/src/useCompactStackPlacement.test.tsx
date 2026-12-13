import { act, render } from '@testing-library/react';
import { useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getCompactStackRoom, useCompactStackPlacement } from './useCompactStackPlacement';

let shell = { top: 0, height: 54 };
let glassHeight = 54;
let refresh: () => void = () => undefined;
let frames: FrameRequestCallback[] = [];

function Bar({ enabled = true }: { enabled?: boolean }) {
  const shellRef = useRef<HTMLDivElement | null>(null);
  const frameRef = useRef<HTMLDivElement | null>(null);
  refresh = useCompactStackPlacement({ enabled, shellRef, frameRef });
  return <div ref={shellRef} data-part="shell"><div ref={frameRef} data-part="glass" /></div>;
}

const root = document.documentElement;
const side = () => root.getAttribute('data-compact-stack-side');
const px = (name: string) => root.style.getPropertyValue(name);
const nextFrame = () => act(() => { frames.splice(0).forEach(run => run(0)); });
const moveBar = (top: number) => {
  shell = { ...shell, top };
  window.dispatchEvent(new Event('neko:compact-surface-layout-change'));
  nextFrame();
};

describe('useCompactStackPlacement', () => {
  beforeEach(() => {
    shell = { top: 300, height: 54 };
    glassHeight = 54;
    vi.stubGlobal('innerHeight', 470);
    frames = [];
    vi.stubGlobal('requestAnimationFrame', (run: FrameRequestCallback) => frames.push(run));
    vi.stubGlobal('cancelAnimationFrame', () => { frames = []; });
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function rect(this: HTMLElement) {
      const height = this.dataset.part === 'glass' ? glassHeight : shell.height;
      return { x: 0, y: shell.top, left: 0, top: shell.top, right: 430, bottom: shell.top + height, width: 430, height, toJSON: () => ({}) } as DOMRect;
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.className = '';
    root.removeAttribute('style');
  });

  it('leaves what grows from the bar above it, and says how much room there is', () => {
    render(<Bar />);
    nextFrame();
    expect(side()).toBe('above');
    expect(px('--compact-stack-room')).toBe('288px');
  });

  it('moves it below a bar parked near the top, clear of an open drawer', () => {
    render(<Bar />);
    nextFrame();
    glassHeight = 124;
    moveBar(60);
    expect(side()).toBe('below');
    expect(px('--compact-stack-glass-extra')).toBe('70px');
    expect(getCompactStackRoom()).toBe(470 - 60 - 124 - 24);
  });

  it('counts the choices that stand between the bar and it', () => {
    render(<Bar />);
    nextFrame();
    moveBar(240);
    expect(side()).toBe('above');
    root.style.setProperty('--compact-choice-above-reserve', '190px');
    refresh();
    nextFrame();
    expect(side()).toBe('below');
  });

  it('writes nothing in the desktop chat window, where the shell places the bar', () => {
    document.body.classList.add('electron-chat-window');
    render(<Bar />);
    nextFrame();
    expect(side()).toBeNull();
    expect(getCompactStackRoom()).toBe(Number.POSITIVE_INFINITY);
  });

  it('takes everything back when the compact bar is gone', () => {
    const view = render(<Bar />);
    nextFrame();
    expect(side()).toBe('above');
    view.rerender(<Bar enabled={false} />);
    expect(side()).toBeNull();
    expect(px('--compact-stack-room')).toBe('');
  });
});
