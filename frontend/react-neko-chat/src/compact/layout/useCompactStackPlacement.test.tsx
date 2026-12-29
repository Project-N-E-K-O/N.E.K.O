import { act, render } from '@testing-library/react';
import { useRef, type CSSProperties } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getCompactHistoryVisibleCap, useCompactStackPlacement } from './useCompactStackPlacement';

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
    expect(px('--compact-stack-room')).toBe(`${470 - 60 - 124 - 24}px`);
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

  it('counts a popover and the choices behind it only once on either side', () => {
    vi.stubGlobal('innerHeight', 900);
    render(<Bar />);
    // 上面有 638px，工具栏和选项合计 350px，面板从聊天条算起占 400px，仍能放下历史。
    root.style.setProperty('--compact-tool-hang-reserve', '180px');
    root.style.setProperty('--compact-choice-above-reserve', '170px');
    root.style.setProperty('--compact-tool-pop-above-reserve', '400px');
    moveBar(650);
    expect(side()).toBe('above');
    // 面板高过选项时它决定剩余空间；矮过选项时仍要让开选项。
    moveBar(600);
    expect(side()).toBe('below');
    root.style.setProperty('--compact-tool-pop-above-reserve', '270px');
    moveBar(620);
    expect(side()).toBe('above');
    moveBar(565);
    expect(side()).toBe('below');

    root.style.removeProperty('--compact-tool-hang-reserve');
    root.style.removeProperty('--compact-choice-above-reserve');
    root.style.removeProperty('--compact-tool-pop-above-reserve');
    root.style.setProperty('--compact-tool-hang-below-reserve', '150px');
    root.style.setProperty('--compact-choice-below-reserve', '170px');
    root.style.setProperty('--compact-tool-pop-below-reserve', '390px');
    moveBar(180);
    expect(side()).toBe('below');
    root.style.setProperty('--compact-tool-pop-below-reserve', '560px');
    moveBar(180);
    expect(side()).toBe('above');
  });

  it('counts the buttons hanging outside the glass, on whichever side they hang', () => {
    render(<Bar />);
    nextFrame();
    // 往上挂：上面剩得少了
    moveBar(240);
    expect(side()).toBe('above');
    root.style.setProperty('--compact-tool-hang-reserve', '150px');
    refresh();
    nextFrame();
    expect(side()).toBe('below');
    // 往下挂：下面也没多少了，还是留在上面
    root.style.setProperty('--compact-tool-hang-reserve', '0px');
    moveBar(300);
    expect(side()).toBe('above');
    moveBar(150);
    expect(side()).toBe('below');
    moveBar(300);
    root.style.setProperty('--compact-tool-hang-below-reserve', '130px');
    moveBar(150);
    expect(side()).toBe('above');
  });

  it('keeps the low music bar above until even that does not fit', () => {
    const musicSide = () => root.getAttribute('data-compact-music-side');
    render(<Bar />);
    nextFrame();
    moveBar(150);
    expect([side(), musicSide()]).toEqual(['below', 'above']);
    moveBar(100);
    expect([side(), musicSide()]).toEqual(['below', 'below']);
    moveBar(120);
    expect(musicSide()).toBe('below');
    moveBar(140);
    expect(musicSide()).toBe('above');
  });

  it('writes nothing in the desktop chat window, where the shell places the bar', () => {
    document.body.classList.add('electron-chat-window');
    render(<Bar />);
    nextFrame();
    expect(side()).toBeNull();
    expect(px('--compact-stack-room')).toBe('');
    expect(getCompactHistoryVisibleCap()).toBe(Number.POSITIVE_INFINITY);
  });

  it('says so once when the height it leaves changes, so the history can follow its newest line', () => {
    const told = vi.fn();
    window.addEventListener('neko:compact-interaction-geometry-refresh', told);
    render(<Bar />);
    nextFrame();
    told.mockClear();
    moveBar(300);
    expect(told).not.toHaveBeenCalled();
    moveBar(280);
    expect(told).toHaveBeenCalledTimes(1);
    root.style.setProperty('--compact-speech-ticker-lift', '33.8px');
    refresh();
    nextFrame();
    expect(told).toHaveBeenCalledTimes(2);
    window.removeEventListener('neko:compact-interaction-geometry-refresh', told);
  });

  it('reads the height left for the history off the stylesheet instead of working it out again', () => {
    render(<><Bar /><section className="compact-export-history-anchor" style={{ '--compact-stack-cap': '274px' } as CSSProperties} /></>);
    nextFrame();
    expect(getCompactHistoryVisibleCap()).toBe(274);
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
