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
    const orbAndPlus = css.match(/\[data-compact-yarn-folded\] :is\(\.compact-input-tool-plus, \.compact-input-tool-toggle\) \* \{[^}]*\}/)?.[0] ?? '';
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

  it('paints the final m=1 tail-less ball frame before invoking onFolded', async () => {
    const { els, fold, onFolded, done } = loneFold();
    try {
      let glassAtCallback = '';
      let transformAtCallback = '';
      onFolded.mockImplementation(() => {
        glassAtCallback = els.shell.style.getPropertyValue('--compact-fold-glass-a');
        transformAtCallback = els.icon.style.transform;
      });
      fold.toggle();
      await advance(FOLD_MS * 1.2);
      expect(onFolded).toHaveBeenCalledTimes(1);
      expect(glassAtCallback).toBe('0.000');
      expect(transformAtCallback).toContain('translate(');
    } finally {
      done();
    }
  });

  it('scales desktop endBox and endOff by --desktop-compact-ball-scale', async () => {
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
    const fold = new CompactYarnFold({
      getElements: () => els,
      desktop: () => true,
      onFolded: () => false,
      onContentHidden: () => {},
    });
    fold.attach();
    try {
      els.shell.style.setProperty('--desktop-compact-ball-scale', '1.5');
      fold.beginUnfold(null, { hold: true });
      const m = /translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)/.exec(els.icon.style.transform);
      expect(m).not.toBeNull();
      // SPEC.desktop: bodyCenter=[23.75,24.6], frame=58 -> base endOff=[-5.25,-4.4]; * 1.5 = [-7.875, -6.6]
      expect(Number(m?.[1])).toBeCloseTo(-7.88, 1);
      expect(Number(m?.[2])).toBeCloseTo(-6.6, 1);
    } finally {
      fold.dispose();
      els.shell.remove();
    }
  });

  it('holds desktop unfold at m=1 until release event (with resnap and timeout fallback)', async () => {
    const phases: string[] = [];
    const onPhase = (e: Event) => {
      phases.push((e as CustomEvent<{ phase: string }>).detail.phase);
    };
    window.addEventListener('neko:compact-yarn-fold-state', onPhase);
    (window as unknown as { __nekoDesktopCompactBallHandoff?: unknown }).__nekoDesktopCompactBallHandoff = {
      shouldHoldUnfold: () => true,
    };
    const props = { onCompactMinimizeRequest: vi.fn(), onCompactUnfoldPainted: vi.fn() };
    const view = render(<App chatSurfaceMode="minimized" {...props} />);
    try {
      view.rerender(<App chatSurfaceMode="compact" {...props} />);
      expect(shell(view.container)).toHaveAttribute('data-compact-yarn-rolling');
      expect(shell(view.container)).toHaveAttribute('data-compact-yarn-folded');
      expect(shell(view.container).style.getPropertyValue('--compact-fold-glass-a')).toBe('0.000');

      // 停在 m=1 等待桌面窗口显形：推进 350ms 期间绝不偷跑展开
      await advance(350);
      expect(shell(view.container).style.getPropertyValue('--compact-fold-glass-a')).toBe('0.000');
      expect(shell(view.container)).toHaveAttribute('data-compact-yarn-rolling');

      // resnap 保持滚动态与 m=1
      act(() => { window.dispatchEvent(new CustomEvent('neko:compact-yarn-unfold-resnap')); });
      expect(shell(view.container)).toHaveAttribute('data-compact-yarn-rolling');
      expect(shell(view.container).style.getPropertyValue('--compact-fold-glass-a')).toBe('0.000');

      // 收到桌面壳释放信号后从 m=1 正常拉线展开到 m=0
      act(() => { window.dispatchEvent(new CustomEvent('neko:compact-yarn-unfold-release')); });
      await advance(FOLD_MS * 1.2);
      expect(shell(view.container)).not.toHaveAttribute('data-compact-yarn-rolling');
      expect(shell(view.container)).not.toHaveAttribute('data-compact-yarn-folded');
      expect(phases).toContain('unfolding');
      expect(phases[phases.length - 1]).toBe('idle');

      // 验证兜底超时：不发 release 事件，超过 650ms 自动释放，绝不卡死
      view.rerender(<App chatSurfaceMode="minimized" {...props} />);
      view.rerender(<App chatSurfaceMode="compact" {...props} />);
      await advance(300);
      expect(shell(view.container).style.getPropertyValue('--compact-fold-glass-a')).toBe('0.000');
      await advance(400 + FOLD_MS * 1.2);
      expect(shell(view.container)).not.toHaveAttribute('data-compact-yarn-rolling');
      expect(shell(view.container)).not.toHaveAttribute('data-compact-yarn-folded');
    } finally {
      delete (window as unknown as { __nekoDesktopCompactBallHandoff?: unknown }).__nekoDesktopCompactBallHandoff;
      window.removeEventListener('neko:compact-yarn-fold-state', onPhase);
    }
  });

  it('locks duplicate toggle during collapse handoff and resets when host aborts', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const { container } = render(<App chatSurfaceMode="compact" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    fireEvent.click(ball(container));
    await advance(FOLD_MS * 1.2);
    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);

    act(() => {
      window.dispatchEvent(new CustomEvent('neko:compact-yarn-collapse-handoff-state', { detail: { pending: true } }));
    });
    expect(shell(container)).toHaveAttribute('data-compact-yarn-handoff');
    // 交接期间忽略重复点击，不把条重新拉回来
    await advance(400);
    fireEvent.click(ball(container));
    await advance(FOLD_MS);
    expect(shell(container)).toHaveAttribute('data-compact-yarn-handoff');

    // 宿主中止交接（reset: true）时干净回到条态
    act(() => {
      window.dispatchEvent(new CustomEvent('neko:compact-yarn-collapse-handoff-state', { detail: { pending: false, reset: true } }));
    });
    expect(shell(container)).not.toHaveAttribute('data-compact-yarn-handoff');
    expect(shell(container)).not.toHaveAttribute('data-compact-yarn-rolling');
    expect(shell(container)).not.toHaveAttribute('data-compact-yarn-folded');
  });

  it('defers reopening compact history until held desktop unfold releases past openM', async () => {
    window.localStorage.setItem('neko.reactChatWindow.compactExportHistoryOpen', 'true');
    (window as unknown as { __nekoDesktopCompactBallHandoff?: unknown }).__nekoDesktopCompactBallHandoff = {
      shouldHoldUnfold: () => true,
    };
    const props = { onCompactMinimizeRequest: vi.fn(), onCompactUnfoldPainted: vi.fn() };
    const view = render(<App chatSurfaceMode="compact" compactChatState="input" {...props} />);
    const handle = () => view.container.querySelector('.compact-history-visibility-handle');
    try {
      expect(handle()).toHaveAttribute('aria-expanded', 'true');
      // 带着展开的历史区收起成毛线球
      fireEvent.click(ball(view.container));
      await advance(FOLD_MS * 1.2);
      expect(props.onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
      expect(handle()).toHaveAttribute('aria-expanded', 'false');

      // 切到 minimized 后以 holdUnfold 恢复到 compact：在桌面端释放前历史区必须保持关闭
      view.rerender(<App chatSurfaceMode="minimized" compactChatState="input" {...props} />);
      view.rerender(<App chatSurfaceMode="compact" compactChatState="input" {...props} />);
      expect(shell(view.container)).toHaveAttribute('data-compact-yarn-folded');
      expect(handle()).toHaveAttribute('aria-expanded', 'false');
      await advance(300);
      expect(handle()).toHaveAttribute('aria-expanded', 'false');

      // 桌面端释放展开后，拉线经过 openM 才把历史区重新打开
      act(() => { window.dispatchEvent(new CustomEvent('neko:compact-yarn-unfold-release')); });
      await advance(FOLD_MS * 1.2);
      expect(handle()).toHaveAttribute('aria-expanded', 'true');
    } finally {
      delete (window as unknown as { __nekoDesktopCompactBallHandoff?: unknown }).__nekoDesktopCompactBallHandoff;
    }
  });

  it('unfreezes phase while preserving static ball styling when pending clears without reset or onFolded returns false', () => {
    const phases: string[] = [];
    const { els, done } = loneFold();
    const fold = new CompactYarnFold({
      getElements: () => els,
      desktop: () => false,
      onFolded: () => false,
      onContentHidden: () => {},
      onRollingChange: (phase) => phases.push(phase),
    });
    fold.attach();
    try {
      // 1. onFolded() returns false -> removes data-compact-yarn-phase (unfreezes geometry sync)
      //    and transitions to idle, while keeping data-compact-yarn-rolling for static ball CSS clipping.
      reduceMotion();
      fold.toggle();
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-phase');
      expect(els.shell).toHaveAttribute('data-compact-yarn-rolling');
      expect(els.shell).toHaveAttribute('data-compact-yarn-folded');
      expect(phases[phases.length - 1]).toBe('idle');

      // 2. setCollapseHandoffPending(true) -> false without reset while at m=1 -> clears handoff/phase
      //    and returns to idle, while preserving data-compact-yarn-rolling for static ball styling.
      fold.setCollapseHandoffPending(true);
      expect(els.shell).toHaveAttribute('data-compact-yarn-phase', 'handoff');
      expect(els.shell).toHaveAttribute('data-compact-yarn-handoff');
      expect(phases[phases.length - 1]).toBe('handoff');
      fold.setCollapseHandoffPending(false);
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-handoff');
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-phase');
      expect(els.shell).toHaveAttribute('data-compact-yarn-rolling');
      expect(phases[phases.length - 1]).toBe('idle');

      // 2b. Late pending:true at m=0 or while unfolding is ignored so bar cannot get stuck locked.
      fold.reset();
      fold.setCollapseHandoffPending(true);
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-handoff');
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-phase');
      expect(phases[phases.length - 1]).toBe('idle');

      // 2c. Collapse handoff timeout fallback: if host never responds after pending:true, auto-resets after 3600ms
      vi.advanceTimersByTime(400);
      fold.toggle();
      fold.setCollapseHandoffPending(true);
      expect(els.shell).toHaveAttribute('data-compact-yarn-handoff');
      expect(els.shell).toHaveAttribute('data-compact-yarn-phase', 'handoff');
      vi.advanceTimersByTime(3600);
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-handoff');
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-rolling');
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-phase');
      expect(phases[phases.length - 1]).toBe('idle');

      // 3. dispose() while held unfolding emits idle and clears phase attr; attach() restores unfolding phase
      fold.reset();
      fold.beginUnfold([200, 120], { hold: true });
      fold.setCollapseHandoffPending(true); // ignored while unfoldHeld
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-handoff');
      expect(els.shell).toHaveAttribute('data-compact-yarn-phase', 'unfolding');
      expect(phases[phases.length - 1]).toBe('unfolding');
      fold.dispose();
      expect(els.shell).not.toHaveAttribute('data-compact-yarn-phase');
      expect(phases[phases.length - 1]).toBe('idle');
      fold.attach();
      expect(els.shell).toHaveAttribute('data-compact-yarn-phase', 'unfolding');
      expect(phases[phases.length - 1]).toBe('unfolding');
    } finally {
      fold.dispose();
      done();
    }
  });
});
