import { StrictMode } from 'react';
import { act, fireEvent, render } from '@testing-library/react';
import App from './App';
import { CompactYarnFold } from './compactYarnFold';
import chatStyles from './styles.css?raw';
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

// 只起一个控制器（不挂 App）：数得清它要了几帧、看得到它写的样子
function loneFold() {
  const svg = () => document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const els = {
    shell: document.createElement('div'),
    frame: document.createElement('div'),
    ball: document.createElement('button'),
    icon: document.createElement('img'),
    under: svg(),
    tail: svg(),
    orb: document.createElement('button'),
  };
  els.frame.append(els.ball, els.orb, els.under);
  els.ball.append(els.icon, els.tail);
  els.shell.append(els.frame);
  document.body.append(els.shell);
  const onFolded = vi.fn();
  const fold = new CompactYarnFold({ getElements: () => els, desktop: () => false, onFolded, onContentHidden: () => {} });
  fold.attach();
  return { els, fold, onFolded, done: () => { fold.dispose(); els.shell.remove(); } };
}

function reduceMotion() {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('prefers-reduced-motion'),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
}

describe('compact yarn fold', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    document.body.classList.remove('react-chat-window-dragging');
    window.localStorage.clear();
  });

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

  it('keeps everything inside the hidden layers off the pointer, not just the layers themselves', () => {
    // 首页 index.css 给条里所有子元素写了 pointer-events: auto：只关外壳的话，藏着的输入框、附件钮照样点得到
    const css = chatStyles.replace(/\/\*[\s\S]*?\*\//g, '');
    const hidden = css.match(/\[data-compact-yarn-folded\] :is\(\.compact-chat-surface-clip[^{]*\) \* \{[^}]*\}/)?.[0] ?? '';
    expect(hidden).toContain('pointer-events: none !important;');
    const orbAndPlus = css.match(/\[data-compact-yarn-folded\]:not\(\[data-compact-yarn-rolling\]\) :is\(\.compact-input-tool-plus, \.compact-input-tool-toggle\) \* \{[^}]*\}/)?.[0] ?? '';
    expect(orbAndPlus).toContain('pointer-events: none !important;');
  });

  it('still folds under React StrictMode (effects mounted, torn down and mounted again)', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const { container } = render(
      <StrictMode>
        <App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />
      </StrictMode>,
    );
    fireEvent.click(ball(container));
    await advance(FOLD_MS * 1.2);
    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['after it rolled all the way into the ball', 1.2],
    ['halfway through', 0.4],
  ])('stops asking for frames once reset %s', async (_when, part) => {
    const { fold, onFolded, done } = loneFold();
    try {
      fold.toggle();
      await advance(FOLD_MS * part);
      expect(onFolded).toHaveBeenCalledTimes(part > 1 ? 1 : 0);
      fold.reset();
      const raf = vi.spyOn(window, 'requestAnimationFrame');
      await advance(3000);
      expect(raf).not.toHaveBeenCalled();
      expect(fold.busy).toBe(false);
      raf.mockRestore();
    } finally {
      done();
    }
  });

  it('leans the bar ball while the whole bar is dragged from rest', async () => {
    const { els, fold, done } = loneFold();
    try {
      let left = 300;
      vi.spyOn(els.ball, 'getBoundingClientRect').mockImplementation(() => ({ left, top: 100, width: 38, height: 38, right: left + 38, bottom: 138, x: left, y: 100, toJSON() {} }) as DOMRect);
      fold.press(true);
      document.body.classList.add('react-chat-window-dragging');
      // 整条往左拖：每帧左移 6px
      for (let i = 0; i < 12; i += 1) {
        left -= 6;
        await advance(16);
      }
      const skew = Number(/skewX\((-?[\d.]+)deg\)/.exec(els.icon.style.transform)?.[1] ?? 0);
      expect(Math.abs(skew)).toBeGreaterThan(1);
    } finally {
      done();
    }
  });

  it('keeps the dragged-away ball rolling without a jump when turned around on its way back, and lands it where the host puts the ball', async () => {
    const { els, fold, done } = loneFold();
    try {
      // 条很高（多行）时收放时长长，球从被拖开的地方滚回来那一段才来得及掉头：这里把时长拉长来复现
      els.shell.style.setProperty('--nk-t-shell', '4000ms');
      vi.spyOn(els.ball, 'getBoundingClientRect').mockReturnValue({ left: 100, top: 100, width: 38, height: 38, right: 138, bottom: 138, x: 100, y: 100, toJSON() {} } as DOMRect);
      const shiftX = () => Number(/translate\((-?[\d.]+)px/.exec(els.icon.style.transform)?.[1] ?? NaN);
      // 没被拖开时收到头的位置：宿主就按条里那颗球摆小球
      fold.beginUnfold(null);
      const home = shiftX();
      fold.reset();
      await advance(400);
      fold.beginUnfold([319, 119]);
      await advance(400);
      const before = shiftX();
      expect(before - home).toBeGreaterThan(20);
      fold.toggle();
      await advance(32);
      // 掉头以后从眼下的位置接着滚，不是一帧跳回条里
      expect(Math.abs(shiftX() - before)).toBeLessThan(20);
      await advance(3000);
      // 收到头落在宿主摆小球的地方，交接时不跳
      expect(Math.abs(shiftX() - home)).toBeLessThan(0.5);
    } finally {
      done();
    }
  });

  it('lets go of the squeezed ball when the release lands somewhere else', async () => {
    const { container } = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={vi.fn()} />);
    const icon = container.querySelector('.compact-chat-minimize-ball-icon') as HTMLElement;
    fireEvent.pointerDown(ball(container), { pointerId: 7, button: 0, buttons: 1, pointerType: 'mouse', clientX: 10, clientY: 10 });
    await advance(300);
    expect(Number(/scale\((-?[\d.]+), (-?[\d.]+)\)/.exec(icon.style.transform)?.[2])).toBeLessThan(0.95);
    // 松手没落回球上（拖出去松手、或被别的东西挡着）：document 上收到的松开也要把球松开
    fireEvent.pointerUp(document, { pointerId: 7, button: 0, pointerType: 'mouse', clientX: 400, clientY: 10 });
    await advance(1200);
    const squeeze = /scale\((-?[\d.]+), (-?[\d.]+)\)/.exec(icon.style.transform);
    expect(Math.abs(Number(squeeze?.[2] ?? 1) - 1)).toBeLessThan(0.01);
  });

  it('still squeezes on a new press after the last release never arrived', async () => {
    const { container } = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={vi.fn()} />);
    const icon = container.querySelector('.compact-chat-minimize-ball-icon') as HTMLElement;
    const squeezeY = () => Number(/scale\((-?[\d.]+), (-?[\d.]+)\)/.exec(icon.style.transform)?.[2] ?? 1);
    // 上一次在任务栏上松手，pointerup 没回到窗口：同一个指针又按下来
    fireEvent.pointerDown(ball(container), { pointerId: 7, button: 0, buttons: 1, pointerType: 'mouse', clientX: 10, clientY: 10 });
    await advance(100);
    fireEvent.pointerDown(ball(container), { pointerId: 7, button: 0, buttons: 1, pointerType: 'mouse', clientX: 10, clientY: 10 });
    await advance(300);
    expect(squeezeY()).toBeLessThan(0.95);
  });

  it('starts unfolding with the tail hanging, the way the ball pinned in place shows it', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const view = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    const tailPath = () => view.container.querySelector('.compact-chat-minimize-ball-tail path')?.getAttribute('d') ?? '';
    // 收到头、线头垂好（宿主没接，条停在小球的样子）：这就是小球线头的样子
    fireEvent.click(ball(view.container));
    await advance(FOLD_MS * 1.2 + 2000);
    const hanging = tailPath();
    expect(hanging).not.toBe('');
    // 宿主收成小球、再放回来：放线的第一帧线头还是垂着的那个样子
    view.rerender(<App chatSurfaceMode="minimized" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    view.rerender(<App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    const nums = (d: string) => (d.match(/-?\d+(?:\.\d+)?/g) ?? []).map(Number);
    const first = nums(tailPath());
    const want = nums(hanging);
    expect(first).toHaveLength(want.length);
    expect(Math.max(...first.map((v, i) => Math.abs(v - want[i])))).toBeLessThan(0.5);
  });

  it('takes the hidden controls out of Tab and clicks while folding, and gives them back when it turns back', async () => {
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" onCompactMinimizeRequest={vi.fn()} />);
    const hidden = () => ['.compact-chat-surface-clip', '.compact-input-tool-toggle']
      .map((selector) => container.querySelector(selector)?.hasAttribute('inert'));
    expect(hidden()).toEqual([false, false]);
    fireEvent.click(ball(container));
    expect(hidden()).toEqual([true, true]);
    expect(ball(container)).not.toHaveAttribute('inert');
    await advance(FOLD_MS * 0.4);
    fireEvent.click(ball(container));
    await advance(FOLD_MS * 1.5);
    expect(hidden()).toEqual([false, false]);
  });

  it('leaves the history open when the second half of a double click on the ball is ignored (reduced motion)', async () => {
    reduceMotion();
    window.localStorage.setItem('neko.reactChatWindow.compactExportHistoryOpen', 'true');
    const props = { onCompactMinimizeRequest: vi.fn(), onCompactUnfoldPainted: vi.fn() };
    const view = render(<App chatSurfaceMode="minimized" compactChatState="input" {...props} />);
    view.rerender(<App chatSurfaceMode="compact" compactChatState="input" {...props} />);
    await advance(40);
    const handle = () => view.container.querySelector('.compact-history-visibility-handle');
    expect(handle()).toHaveAttribute('aria-expanded', 'true');
    // 点小球的那一下的第二下落在条里的球上：不算，历史区也不该被收
    fireEvent.click(ball(view.container));
    await advance(40);
    expect(props.onCompactMinimizeRequest).not.toHaveBeenCalled();
    expect(handle()).toHaveAttribute('aria-expanded', 'true');
  });
});
