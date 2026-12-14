import { useRef } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CompactToolPopover,
  PlayTogetherPopoverContent,
  WatchTogetherPopoverContent,
  parseWatchTogetherInput,
  type CompactToolPopoverCloseReason,
  type CompactToolPopoverReserve,
  type CompactToolPopoverSpec,
} from './CompactToolPopover';
import { getCompactToolbarLayout } from './compactToolbarGeometry';

function PopoverHost({
  open = true,
  spec,
  direction = 'down',
  onClose = () => {},
  onReserveChange,
}: {
  open?: boolean;
  spec: CompactToolPopoverSpec | null;
  direction?: 'up' | 'down';
  onClose?: (reason: CompactToolPopoverCloseReason) => void;
  onReserveChange?: (reserve: CompactToolPopoverReserve) => void;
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
        onReserveChange={onReserveChange}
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

  it('restores keyboard focus to the last valid anchor when closed without outside pointer/blur, even if anchorElement becomes null', () => {
    const anchor = document.createElement('button');
    document.body.appendChild(anchor);
    function FocusHost({ open, passAnchor }: { open: boolean; passAnchor: boolean }) {
      const rootRef = useRef<HTMLDivElement | null>(null);
      const layout = getCompactToolbarLayout({ width: 430, count: 6, direction: 'down', glassEdge: 0 });
      const spec: CompactToolPopoverSpec = {
        id: 'play',
        title: 'Play together',
        ariaLabel: 'Play together',
        autoFocus: 'first',
        content: <PlayTogetherPopoverContent onSelect={() => {}} />,
      };
      return (
        <div ref={rootRef} className="compact-tool-hang">
          <CompactToolPopover
            open={open}
            spec={open ? spec : null}
            anchorSlot={layout.slots[0] ?? null}
            layout={layout}
            glassTop={-54}
            rootRef={rootRef}
            anchorElement={passAnchor ? anchor : null}
            onClose={() => {}}
          />
        </div>
      );
    }

    const { rerender, unmount } = render(<FocusHost open passAnchor />);
    const firstGame = screen.getByRole('dialog').querySelector('[data-play-game-id="soccer"]') as HTMLElement;
    expect(document.activeElement).toBe(firstGame);

    // 模拟 Esc 关闭：调用方把 open 置 false 且把 anchorElement 置 null，焦点仍回到原锚点
    rerender(<FocusHost open={false} passAnchor={false} />);
    expect(document.activeElement).toBe(anchor);

    // 重新打开后点外部关闭：不应把焦点抢回原锚点
    rerender(<FocusHost open passAnchor />);
    expect(document.activeElement).toBe(screen.getByRole('dialog').querySelector('[data-play-game-id="soccer"]'));
    const outsideBtn = document.createElement('button');
    document.body.appendChild(outsideBtn);
    fireEvent.pointerDown(outsideBtn);
    outsideBtn.focus();
    rerender(<FocusHost open={false} passAnchor={false} />);
    expect(document.activeElement).toBe(outsideBtn);

    unmount();
    outsideBtn.remove();
    anchor.remove();
  });

  it('avoids overlapping home side floating buttons horizontally and stays within viewport', () => {
    const originalInnerWidth = window.innerWidth;
    const originalInnerHeight = window.innerHeight;
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1280 });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 800 });

    const sideBtn = document.createElement('div');
    sideBtn.id = 'live2d-floating-buttons';
    const child = document.createElement('button');
    child.id = 'live2d-btn-mic';
    sideBtn.appendChild(child);
    document.body.appendChild(sideBtn);
    // 侧边按钮占据 x ∈ [160, 204]，位于聊天条中心（x = 315）左侧
    vi.spyOn(child, 'getBoundingClientRect').mockReturnValue(new DOMRect(160, 120, 44, 300));

    const specA: CompactToolPopoverSpec = {
      id: 'play',
      title: 'Play together',
      ariaLabel: 'Play together',
      content: <PlayTogetherPopoverContent onSelect={() => {}} />,
    };
    const specB: CompactToolPopoverSpec = {
      id: 'play',
      title: 'Play together',
      ariaLabel: 'Play together',
      content: <PlayTogetherPopoverContent onSelect={() => {}} />,
    };
    const { container, rerender, unmount } = render(<PopoverHost open spec={specA} />);
    const root = container.querySelector('.compact-tool-hang') as HTMLElement;
    const wrap = container.querySelector('.compact-tool-pop-wrap') as HTMLElement;
    const panel = container.querySelector('.compact-tool-pop') as HTMLElement;

    // 挂件起点 x = 100，条宽 430（中心 315）；槽 0 在相对位置 x ≈ 100，面板宽 320，不避让时左沿会落在 x ≈ 40 压住侧边按钮
    vi.spyOn(root, 'getBoundingClientRect').mockReturnValue(new DOMRect(100, 200, 0, 0));
    Object.defineProperty(panel, 'offsetWidth', { configurable: true, value: 320 });
    Object.defineProperty(panel, 'offsetHeight', { configurable: true, value: 120 });

    // 复用同一实例 rerender 触发重新测量与定位
    rerender(<PopoverHost open spec={specB} />);

    const relLeft = Number.parseFloat(wrap.style.left);
    const absLeft = 100 + relLeft;
    const absRight = absLeft + 320;
    // 面板必须让开侧边按钮右沿（204 + 8 = 212）且完全留在视口内
    expect(absLeft).toBeGreaterThanOrEqual(212);
    expect(absRight).toBeLessThanOrEqual(1280 - 12);

    unmount();
    sideBtn.remove();
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalInnerWidth });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
  });

  it('reports upward bubble-lift reserve when opened above and resets immediately on close', () => {
    const reserves: CompactToolPopoverReserve[] = [];
    const originalInnerHeight = window.innerHeight;
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 900 });
    const spec: CompactToolPopoverSpec = {
      id: 'sticker',
      title: 'Stickers',
      ariaLabel: 'Stickers',
      content: <div>stickers</div>,
    };
    const { container, rerender, unmount } = render(
      <PopoverHost
        open
        direction="up"
        spec={spec}
        onReserveChange={r => reserves.push(r)}
      />,
    );
    const root = container.querySelector('.compact-tool-hang') as HTMLElement;
    const wrap = container.querySelector('.compact-tool-pop-wrap') as HTMLElement;
    const panel = container.querySelector('.compact-tool-pop') as HTMLElement;

    vi.spyOn(root, 'getBoundingClientRect').mockReturnValue(new DOMRect(120, 760, 0, 0));
    Object.defineProperty(panel, 'offsetWidth', { configurable: true, value: 320 });
    Object.defineProperty(panel, 'offsetHeight', { configurable: true, value: 240 });

    rerender(
      <PopoverHost
        open
        direction="up"
        spec={{ ...spec, layoutVersion: 'measured' }}
        onReserveChange={r => reserves.push(r)}
      />,
    );

    expect(wrap.getAttribute('data-side')).toBe('above');
    expect(wrap.style.getPropertyValue('--hang-pop-origin-x')).not.toBe('');
    const lastOpen = reserves[reserves.length - 1];
    expect(lastOpen.above).toBeGreaterThan(240);
    expect(lastOpen.below).toBe(0);

    // Closing resets reserve immediately even while exit animation runs
    rerender(
      <PopoverHost
        open={false}
        direction="up"
        spec={null}
        onReserveChange={r => reserves.push(r)}
      />,
    );
    expect(reserves[reserves.length - 1]).toEqual({ above: 0, below: 0 });

    unmount();
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
  });

  it('suppresses window-blur dismissal while suppressBlurCloseRef.current is true', () => {
    const onClose = vi.fn();
    const suppressBlurCloseRef = { current: true };
    const spec: CompactToolPopoverSpec = {
      id: 'sticker',
      title: 'Stickers',
      ariaLabel: 'Stickers',
      suppressBlurCloseRef,
      content: <div>Upload form</div>,
    };

    render(<PopoverHost open spec={spec} onClose={onClose} />);
    fireEvent(window, new Event('blur'));
    expect(onClose).not.toHaveBeenCalled();

    suppressBlurCloseRef.current = false;
    fireEvent(window, new Event('blur'));
    expect(onClose).toHaveBeenCalledWith('blur');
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
