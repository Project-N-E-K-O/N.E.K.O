import { act, fireEvent, render } from '@testing-library/react';
import App from './App';
import '../../../static/app/app-react-chat-window/yarn-ball.js';

// 聊天条 ↔ 毛线球的收放（拉线头）：整段只由一个进度数决定，所以中途再点就是掉头；
// 双击只算一下；从小球放回条时，落在条里那颗球上的紧接着的一下不算（原地再点是展开，不是马上又收回去）。
// jsdom 里没有样式库变量，一行的条收成小球按 --nk-t-shell 的兜底 1300ms × 0.75 ≈ 975ms 算。
const FOLD_MS = 975;

function ball(container: HTMLElement) {
  return container.querySelector('.compact-chat-minimize-ball') as HTMLButtonElement;
}
function shell(container: HTMLElement) {
  return container.querySelector('.compact-chat-surface-shell') as HTMLElement;
}
async function advance(ms: number) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

describe('compact yarn fold', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('rolls the bar into the ball first and only then asks the host to show the ball', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const { container } = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    fireEvent.click(ball(container));
    expect(shell(container)).toHaveAttribute('data-compact-yarn-rolling');
    expect(shell(container)).toHaveAttribute('data-compact-yarn-folded');
    await advance(FOLD_MS * 0.6);
    expect(onCompactMinimizeRequest).not.toHaveBeenCalled();
    await advance(FOLD_MS * 0.6);
    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
  });

  it('turns back when the ball is clicked again halfway, and the host is never asked', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const { container } = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    fireEvent.click(ball(container));
    await advance(FOLD_MS * 0.5);
    fireEvent.click(ball(container));
    await advance(FOLD_MS * 1.5);
    expect(onCompactMinimizeRequest).not.toHaveBeenCalled();
    // 回到条：玻璃、字、把手都回来，收放留下的东西全清掉
    expect(shell(container)).not.toHaveAttribute('data-compact-yarn-rolling');
    expect(shell(container)).not.toHaveAttribute('data-compact-yarn-folded');
    expect(shell(container).style.getPropertyValue('--compact-fold-clip')).toBe('');
  });

  it('counts a double click as one click', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const { container } = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    fireEvent.click(ball(container));
    await advance(120);
    fireEvent.click(ball(container));
    await advance(FOLD_MS * 1.2);
    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
  });

  it('unfolds from the ball, and the click that lands on the bar ball right away does not fold it back', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const onCompactUnfoldPainted = vi.fn();
    const props = { onCompactMinimizeRequest, onCompactUnfoldPainted };
    const view = render(<App chatSurfaceMode="minimized" {...props} />);
    view.rerender(<App chatSurfaceMode="compact" {...props} />);
    // 第一帧就是小球的样子：字藏着，玻璃收成一根线以下
    expect(shell(view.container)).toHaveAttribute('data-compact-yarn-folded');
    expect(shell(view.container).style.getPropertyValue('--compact-fold-glass-a')).toBe('0.000');
    await advance(40);
    expect(onCompactUnfoldPainted).toHaveBeenCalled();
    // 点小球的那一下的第二下（双击）落在条里的球上：不算
    fireEvent.click(ball(view.container));
    await advance(FOLD_MS * 1.3);
    expect(onCompactMinimizeRequest).not.toHaveBeenCalled();
    expect(shell(view.container)).not.toHaveAttribute('data-compact-yarn-folded');
    // 放完以后再点，照常收起
    fireEvent.click(ball(view.container));
    await advance(FOLD_MS * 1.2);
    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
  });

  it('folds back into the ball when clicked while it is still unfolding', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const view = render(<App chatSurfaceMode="minimized" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    view.rerender(<App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    await advance(FOLD_MS * 0.45);
    fireEvent.click(ball(view.container));
    expect(onCompactMinimizeRequest).not.toHaveBeenCalled();
    await advance(FOLD_MS * 0.6);
    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
  });

  it('does not offer the "collapse into a ball" hint while the ball is rolling', async () => {
    const { container } = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={vi.fn()} />);
    expect(ball(container)).toHaveAttribute('data-neko-tooltip');
    fireEvent.click(ball(container));
    expect(ball(container)).not.toHaveAttribute('data-neko-tooltip');
  });

  it('forgets a half-done fold when the host closes the window', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const { container } = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    fireEvent.click(ball(container));
    await advance(FOLD_MS * 0.4);
    act(() => { window.dispatchEvent(new Event('react-chat-window:closed')); });
    await advance(FOLD_MS);
    expect(onCompactMinimizeRequest).not.toHaveBeenCalled();
    expect(shell(container)).not.toHaveAttribute('data-compact-yarn-rolling');
    expect(shell(container)).not.toHaveAttribute('data-compact-yarn-folded');
  });
});
