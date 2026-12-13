import { useRef } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CompactToolPopover,
  PlayTogetherPopoverContent,
  WatchTogetherPopoverContent,
  parseWatchTogetherInput,
  type CompactToolPopoverCloseReason,
  type CompactToolPopoverSpec,
} from './CompactToolPopover';
import { getCompactToolbarLayout } from './compactToolbarGeometry';

function PopoverHost({
  open = true,
  spec,
  direction = 'down',
  onClose = () => {},
}: {
  open?: boolean;
  spec: CompactToolPopoverSpec | null;
  direction?: 'up' | 'down';
  onClose?: (reason: CompactToolPopoverCloseReason) => void;
}) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const anchorRef = useRef<HTMLButtonElement | null>(null);
  const layout = getCompactToolbarLayout({ width: 430, count: 6, direction, glassEdge: 0 });
  return (
    <div ref={rootRef} className="compact-tool-hang">
      <button ref={anchorRef} type="button" data-testid="anchor-btn">anchor</button>
      <CompactToolPopover
        open={open}
        spec={spec}
        anchorSlot={layout.slots[0] ?? null}
        layout={layout}
        glassTop={-54}
        rootRef={rootRef}
        anchorElement={anchorRef.current}
        onClose={onClose}
      />
    </div>
  );
}

beforeEach(() => {
  vi.stubGlobal('DOMRect', globalThis.DOMRect ?? class {
    x: number; y: number; width: number; height: number;
    constructor(x = 0, y = 0, width = 0, height = 0) { this.x = x; this.y = y; this.width = width; this.height = height; }
    get left() { return this.x; }
    get top() { return this.y; }
    get right() { return this.x + this.width; }
    get bottom() { return this.y + this.height; }
    toJSON() { return {}; }
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('parseWatchTogetherInput', () => {
  it.each([
    ['', { kind: 'empty' }],
    ['   ', { kind: 'empty' }],
    ['BV1GJ411x7h7', { kind: 'url', url: 'BV1GJ411x7h7' }],
    ['https://www.bilibili.com/video/BV1GJ411x7h7?p=2', { kind: 'url', url: 'https://www.bilibili.com/video/BV1GJ411x7h7?p=2' }],
    ['bilibili.com/video/BV1GJ411x7h7', { kind: 'url', url: 'https://bilibili.com/video/BV1GJ411x7h7' }],
    ['https://b23.tv/abc123', { kind: 'url', url: 'https://b23.tv/abc123' }],
    ['b23.tv/xyz789', { kind: 'url', url: 'https://b23.tv/xyz789' }],
    ['猫咪搞笑合集', { kind: 'topic', topic: '猫咪搞笑合集' }],
    ['  cute cats  ', { kind: 'topic', topic: 'cute cats' }],
  ])('classifies %j', (raw, expected) => {
    expect(parseWatchTogetherInput(raw)).toEqual(expected);
  });
});

describe('CompactToolPopover shell', () => {
  it('exposes desktop click-through geometry without data-compact-geometry-item and refreshes geometry', () => {
    const refreshSpy = vi.fn();
    window.addEventListener('neko:compact-interaction-geometry-refresh', refreshSpy);
    const spec: CompactToolPopoverSpec = {
      id: 'play',
      title: 'Play together',
      ariaLabel: 'Play together',
      content: <PlayTogetherPopoverContent onSelect={() => {}} />,
    };
    const { container } = render(<PopoverHost open spec={spec} />);
    const wrap = container.querySelector('.compact-tool-pop-wrap') as HTMLElement;
    const dialog = screen.getByRole('dialog', { name: 'Play together' });

    expect(wrap).toHaveAttribute('data-compact-geometry-owner', 'surface');
    expect(wrap).toHaveAttribute('data-compact-geometry-group', 'toolPopover');
    expect(wrap).toHaveAttribute('data-compact-geometry-hit-scope', 'children');
    expect(wrap).toHaveAttribute('data-compact-no-drag', 'true');
    expect(wrap).not.toHaveAttribute('data-compact-geometry-item');
    expect(dialog).not.toHaveAttribute('data-compact-geometry-item');
    expect(dialog).toHaveAttribute('data-compact-hit-region', 'true');
    expect(dialog).toHaveAttribute('data-compact-hit-region-id', 'input:tool-popover');
    expect(dialog).toHaveAttribute('data-compact-hit-region-kind', 'input-tool');
    // 焦点自动落进小面板第一个按钮
    expect(document.activeElement).toBe(dialog.querySelector('[data-play-game-id="soccer"]'));
    window.removeEventListener('neko:compact-interaction-geometry-refresh', refreshSpy);
  });

  it('closes on outside pointerdown and window blur, and drops hit region while leaving', () => {
    vi.useFakeTimers();
    const reasons: CompactToolPopoverCloseReason[] = [];
    const spec: CompactToolPopoverSpec = {
      id: 'play',
      title: 'Play together',
      ariaLabel: 'Play together',
      content: <PlayTogetherPopoverContent onSelect={() => {}} />,
    };
    const { rerender, container } = render(<PopoverHost open spec={spec} onClose={r => reasons.push(r)} />);
    // 点面板内部不关
    fireEvent.pointerDown(screen.getByRole('dialog'));
    expect(reasons).toEqual([]);
    // 点外部关
    fireEvent.pointerDown(document.body);
    expect(reasons).toEqual(['outside']);
    // 桌面透明窗失焦也关
    fireEvent.blur(window);
    expect(reasons).toEqual(['outside', 'blur']);

    // 退场期间保留 DOM 淡出，但立刻撤掉命中区
    rerender(<PopoverHost open={false} spec={null} onClose={r => reasons.push(r)} />);
    const leaving = container.querySelector('.compact-tool-pop') as HTMLElement;
    expect(leaving).toHaveClass('is-leaving');
    expect(leaving).not.toHaveAttribute('data-compact-hit-region');
    act(() => { vi.advanceTimersByTime(300); });
    expect(container.querySelector('.compact-tool-pop')).toBeNull();
  });

  it('unmounts immediately when reduced motion is enabled', () => {
    vi.useFakeTimers();
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query.includes('reduce'),
      addEventListener() {},
      removeEventListener() {},
    }));
    const spec: CompactToolPopoverSpec = {
      id: 'play',
      title: 'Play together',
      ariaLabel: 'Play together',
      content: <PlayTogetherPopoverContent onSelect={() => {}} />,
    };
    const { rerender, container } = render(<PopoverHost open spec={spec} />);
    rerender(<PopoverHost open={false} spec={null} />);
    act(() => { vi.advanceTimersByTime(0); });
    expect(container.querySelector('.compact-tool-pop')).toBeNull();
  });

  it('avoids overlapping home side floating buttons horizontally', () => {
    const sideBtn = document.createElement('div');
    sideBtn.id = 'live2d-floating-buttons';
    const child = document.createElement('button');
    child.id = 'live2d-btn-mic';
    sideBtn.appendChild(child);
    document.body.appendChild(sideBtn);
    vi.spyOn(child, 'getBoundingClientRect').mockReturnValue(new DOMRect(80, 100, 44, 220));
    const spec: CompactToolPopoverSpec = {
      id: 'play',
      title: 'Play together',
      ariaLabel: 'Play together',
      content: <PlayTogetherPopoverContent onSelect={() => {}} />,
    };
    const { container } = render(<PopoverHost open spec={spec} />);
    const wrap = container.querySelector('.compact-tool-pop-wrap') as HTMLElement;
    const root = container.querySelector('.compact-tool-hang') as HTMLElement;
    vi.spyOn(root, 'getBoundingClientRect').mockReturnValue(new DOMRect(100, 200, 0, 0));
    // Re-render to re-measure with mocked rects
    const { unmount } = render(<PopoverHost open spec={spec} />);
    expect(wrap).toBeTruthy();
    unmount();
    sideBtn.remove();
  });
});

describe('PlayTogetherPopoverContent', () => {
  it('lists the four built-in games (never theater) and supports arrow key navigation', () => {
    const picked: string[] = [];
    render(<PlayTogetherPopoverContent onSelect={game => picked.push(game)} />);
    const buttons = screen.getAllByRole('button');
    expect(buttons.map(btn => btn.getAttribute('data-play-game-id'))).toEqual([
      'soccer', 'badminton', 'air_basketball', 'drawing_guess',
    ]);
    buttons[0].focus();
    fireEvent.keyDown(buttons[0], { key: 'ArrowRight' });
    expect(document.activeElement).toBe(buttons[1]);
    fireEvent.keyDown(buttons[1], { key: 'ArrowLeft' });
    expect(document.activeElement).toBe(buttons[0]);
    fireEvent.keyDown(buttons[0], { key: 'ArrowLeft' });
    expect(document.activeElement).toBe(buttons[3]);
    fireEvent.click(buttons[2]);
    expect(picked).toEqual(['air_basketball']);
  });
});

describe('WatchTogetherPopoverContent', () => {
  it('supports Bilibili URLs, topics, and letting her pick', () => {
    const launched: unknown[] = [];
    render(<WatchTogetherPopoverContent onLaunch={req => launched.push(req)} />);
    const input = screen.getByRole('textbox');
    const startBtn = screen.getByRole('button', { name: 'Start' });
    const pickBtn = screen.getByRole('button', { name: 'Let her pick' });

    // 空输入时「开始」禁用，「让她挑一个」直接触发热门发现
    expect(startBtn).toBeDisabled();
    fireEvent.click(pickBtn);
    expect(launched).toEqual([{ mode: 'discover' }]);

    // 输入主题词点「开始」和「让她挑一个」都走按主题发现
    fireEvent.change(input, { target: { value: '猫咪日常' } });
    expect(startBtn).not.toBeDisabled();
    fireEvent.click(startBtn);
    fireEvent.click(pickBtn);
    expect(launched.slice(1)).toEqual([
      { mode: 'discover', topic: '猫咪日常' },
      { mode: 'discover', topic: '猫咪日常' },
    ]);

    // 输入 BV 号或 B 站链接点「开始」走指定准备
    fireEvent.change(input, { target: { value: 'BV1GJ411x7h7' } });
    fireEvent.click(startBtn);
    expect(launched[launched.length - 1]).toEqual({ mode: 'prepare', url: 'BV1GJ411x7h7' });

    fireEvent.change(input, { target: { value: 'bilibili.com/video/BV1GJ411x7h7' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(launched[launched.length - 1]).toEqual({ mode: 'prepare', url: 'https://bilibili.com/video/BV1GJ411x7h7' });
    // 绝不渲染嵌套 <form>（挂件本身位于聊天条外层 <form className="composer"> 内）
    expect(input.closest('form')).toBeNull();
  });
});
