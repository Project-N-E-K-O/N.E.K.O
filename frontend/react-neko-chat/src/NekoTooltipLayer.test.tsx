import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import NekoTooltipLayer from './NekoTooltipLayer';
import chatStyles from './styles.css?raw';

afterEach(() => {
  vi.useRealTimers();
});

describe('NekoTooltipLayer', () => {
  it('inherits the capture mask of an anchor inside a masked region, and only then (#3474)', () => {
    render(
      <>
        <div data-neko-capture-mask="choices">
          <button type="button" data-neko-tooltip="Synthetic option text">A</button>
        </div>
        <button type="button" data-neko-tooltip="Open history">History</button>
        <NekoTooltipLayer />
      </>,
    );

    const masked = screen.getByRole('button', { name: 'A' });
    act(() => masked.focus());
    expect(screen.getByRole('tooltip')).toHaveAttribute('data-neko-capture-mask', 'choices');
    act(() => masked.blur());

    const plain = screen.getByRole('button', { name: 'History' });
    act(() => plain.focus());
    expect(screen.getByRole('tooltip')).not.toHaveAttribute('data-neko-capture-mask');
    act(() => plain.blur());
  });

  it('shows custom tooltip copy for keyboard focus without a native title', () => {
    render(
      <>
        <button type="button" data-neko-tooltip="打开历史记录">历史</button>
        <NekoTooltipLayer />
      </>,
    );

    const button = screen.getByRole('button', { name: '历史' });
    expect(button).not.toHaveAttribute('title');

    act(() => button.focus());
    const tooltip = screen.getByRole('tooltip');
    expect(tooltip).toHaveTextContent('打开历史记录');
    expect(button).toHaveAttribute('aria-describedby', tooltip.id);

    act(() => button.blur());
    expect(screen.queryByRole('tooltip')).toBeNull();
    expect(button).not.toHaveAttribute('aria-describedby');
  });

  it('uses a short delay for pointer hover and closes when the pointer leaves', () => {
    vi.useFakeTimers();
    render(
      <>
        <button type="button" data-neko-tooltip="截图">截图按钮</button>
        <NekoTooltipLayer />
      </>,
    );

    const button = screen.getByRole('button', { name: '截图按钮' });
    fireEvent.pointerOver(button);
    expect(screen.queryByRole('tooltip')).toBeNull();

    act(() => vi.advanceTimersByTime(320));
    expect(screen.getByRole('tooltip')).toHaveTextContent('截图');

    fireEvent.pointerOut(button);
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('keeps compact minimize copy above the button with in-wheel tooltip styling', () => {
    render(
      <>
        <button
          type="button"
          data-neko-tooltip="最小化聊天框"
          data-neko-tooltip-variant="compact-tool"
          data-neko-tooltip-placement="top"
        >
          最小化
        </button>
        <NekoTooltipLayer />
      </>,
    );

    const button = screen.getByRole('button', { name: '最小化' });
    vi.spyOn(button, 'getBoundingClientRect').mockImplementation(() => ({
      x: 20,
      y: 100,
      left: 20,
      top: 100,
      right: 66,
      bottom: 146,
      width: 46,
      height: 46,
      toJSON: () => ({}),
    }));

    act(() => button.focus());
    expect(screen.getByRole('tooltip')).toHaveAttribute('data-variant', 'compact-tool');
    expect(screen.getByRole('tooltip')).toHaveAttribute('data-placement', 'top');
    expect(chatStyles).toMatch(
      /\.neko-chat-tooltip\[data-variant="compact-tool"\]::after\s*\{\s*content: none;/,
    );
  });

  it('dismisses a visible tooltip instead of following viewport movement', () => {
    render(
      <>
        <button type="button" data-neko-tooltip="最小化聊天框">最小化</button>
        <NekoTooltipLayer />
      </>,
    );

    act(() => screen.getByRole('button', { name: '最小化' }).focus());
    expect(screen.getByRole('tooltip')).toBeInTheDocument();

    fireEvent.scroll(window);
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('does not reopen a dismissed tooltip when pointer focus follows pointerdown', () => {
    render(
      <>
        <button type="button" data-neko-tooltip="最小化聊天框">最小化</button>
        <NekoTooltipLayer />
      </>,
    );

    const button = screen.getByRole('button', { name: '最小化' });
    fireEvent.pointerDown(button);
    act(() => button.focus());
    fireEvent.pointerUp(button);

    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('flips a preferred top tooltip below when the viewport has no top space', () => {
    render(
      <>
        <button
          type="button"
          data-neko-tooltip="最小化聊天框"
          data-neko-tooltip-placement="top"
        >
          最小化
        </button>
        <NekoTooltipLayer />
      </>,
    );

    const button = screen.getByRole('button', { name: '最小化' });
    vi.spyOn(button, 'getBoundingClientRect').mockImplementation(() => ({
      x: 20,
      y: 4,
      left: 20,
      top: 4,
      right: 66,
      bottom: 50,
      width: 46,
      height: 46,
      toJSON: () => ({}),
    }));

    act(() => button.focus());
    expect(screen.getByRole('tooltip')).toHaveAttribute('data-placement', 'bottom');
  });

  it('dismisses a visible tooltip when its anchor changes position', () => {
    let frameCallback: FrameRequestCallback | null = null;
    const requestFrame = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
      frameCallback = callback;
      return 17;
    });
    const cancelFrame = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});

    try {
      render(
        <>
          <button type="button" data-neko-tooltip="最小化聊天框">最小化</button>
          <NekoTooltipLayer />
        </>,
      );

      const button = screen.getByRole('button', { name: '最小化' });
      let left = 20;
      vi.spyOn(button, 'getBoundingClientRect').mockImplementation(() => ({
        x: left,
        y: 40,
        left,
        top: 40,
        right: left + 46,
        bottom: 86,
        width: 46,
        height: 46,
        toJSON: () => ({}),
      }));

      act(() => button.focus());
      expect(screen.getByRole('tooltip')).toBeInTheDocument();
      expect(frameCallback).not.toBeNull();

      left = 26;
      act(() => frameCallback?.(16));
      expect(screen.queryByRole('tooltip')).toBeNull();
    } finally {
      requestFrame.mockRestore();
      cancelFrame.mockRestore();
    }
  });

  it('keeps one restrained frosted tooltip style (the compact drawer reuses it, no wheel-only bubble)', () => {
    const genericRule = chatStyles.match(/\.neko-chat-tooltip\s*\{[\s\S]*?\n\}/)?.[0] ?? '';

    expect(genericRule).toContain('border-radius: 10px');
    expect(genericRule).toContain('backdrop-filter: blur(16px)');
    expect(chatStyles).not.toContain('.compact-input-tool-tooltip');
  });

  it('shows an only-truncated tooltip only while its label is cut off by an ellipsis', () => {
    render(
      <>
        <button type="button" data-neko-tooltip="Import image" data-neko-tooltip-only-truncated=".label">
          <span className="label">Import image</span>
        </button>
        <NekoTooltipLayer />
      </>,
    );
    const button = screen.getByRole('button', { name: 'Import image' });
    const label = button.querySelector('.label') as HTMLElement;
    Object.defineProperty(label, 'clientWidth', { configurable: true, value: 60 });

    // 字放得下：不出提示
    Object.defineProperty(label, 'scrollWidth', { configurable: true, value: 60 });
    act(() => button.focus());
    expect(screen.queryByRole('tooltip')).toBeNull();
    act(() => button.blur());

    // 被省略号截断：悬停提示里给完整名字
    Object.defineProperty(label, 'scrollWidth', { configurable: true, value: 96 });
    act(() => button.focus());
    expect(screen.getByRole('tooltip')).toHaveTextContent('Import image');
    act(() => button.blur());
  });

  it('hides pointer focus chrome while preserving a custom keyboard focus indicator', () => {
    expect(chatStyles).toMatch(
      /\.compact-chat-minimize-ball:focus:not\(:focus-visible\)\s*\{[\s\S]*?outline: none;[\s\S]*?box-shadow: none;/,
    );
    expect(chatStyles).toMatch(
      /\.compact-chat-minimize-ball:focus-visible\s*\{[\s\S]*?outline: 2px solid var\(--nk-primary-ink-base\);/,
    );
  });

  it('pauses floating emoji tools while hovered or keyboard-focused', () => {
    expect(chatStyles).toMatch(
      /\.composer-icon-popover \.composer-icon-button:is\(:hover, :focus-visible\)\s*\{\s*animation-play-state: paused;/,
    );
  });
});
