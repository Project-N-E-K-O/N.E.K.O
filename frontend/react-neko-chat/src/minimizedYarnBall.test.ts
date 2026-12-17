// 网页上收起后的小球（宿主脚本 static/app/app-react-chat-window/minimized-yarn-ball.js）。
// 小球落在刚点过它、没动过的鼠标底下时，浏览器会补一次移入：气泡不能因此自己弹出来；鼠标真的动了才补上那一下。
import { initYarnBall } from '../../app-shell/src/chat-host/yarn-ball';

initYarnBall();

type Parts = Record<string, unknown> & {
  minimized: boolean;
  ensureMinimizedYarnParts?: (icon: HTMLElement) => unknown;
  syncMinimizedYarnBall?: () => void;
  pinMinimizedYarnGhost?: () => { x: number; y: number } | null;
  releaseMinimizedYarnGhost?: () => void;
  pingMinimizedYarnBall?: () => void;
  getMinimizedBallAnchorRect?: (handle: HTMLElement) => { left: number; right: number; top: number; bottom: number };
};

function moveEvent(dx: number, dy: number) {
  const e = new MouseEvent('pointermove', { bubbles: true, clientX: 10, clientY: 10 });
  Object.defineProperty(e, 'pointerType', { value: 'mouse' });
  Object.defineProperty(e, 'movementX', { value: dx });
  Object.defineProperty(e, 'movementY', { value: dy });
  return e;
}
function enterEvent() {
  const e = new MouseEvent('pointerenter', { bubbles: false });
  Object.defineProperty(e, 'pointerType', { value: 'mouse' });
  return e;
}

describe('minimized yarn ball (host)', () => {
  let parts: Parts;
  let shell: HTMLElement;
  let handle: HTMLElement;
  let icon: HTMLImageElement;

  beforeAll(async () => {
    // jsdom 没有 PointerEvent：用 MouseEvent 补一个，能带 pointerType
    if (typeof (window as unknown as { PointerEvent?: unknown }).PointerEvent !== 'function') {
      class FakePointerEvent extends MouseEvent {
        pointerType: string;
        constructor(type: string, init: MouseEventInit & { pointerType?: string } = {}) {
          super(type, init);
          this.pointerType = init.pointerType || '';
        }
      }
      (window as unknown as { PointerEvent: unknown }).PointerEvent = FakePointerEvent;
    }
    shell = document.createElement('div');
    shell.id = 'react-chat-window-shell';
    handle = document.createElement('div');
    handle.id = 'react-chat-window-drag-handle';
    icon = document.createElement('img');
    icon.className = 'react-chat-minimized-icon';
    handle.appendChild(icon);
    shell.appendChild(handle);
    document.body.appendChild(shell);
    parts = {
      minimized: false,
      getShell: () => shell,
      getHeader: () => handle,
      isElectronChatWindow: () => false,
    };
    (window as unknown as { __appReactChatWindowParts: Parts }).__appReactChatWindowParts = parts;
    // 宿主的经典脚本，没有类型声明；装上 window.__appReactChatWindowParts 之后再载入
    // @ts-expect-error -- classic global script without a declaration file
    await import('../../../static/app/app-react-chat-window/minimized-yarn-ball.js');
  });

  function minimize() {
    parts.minimized = true;
    shell.classList.add('is-minimized');
    shell.setAttribute('data-neko-yarn-skin', 'yarn');
    parts.ensureMinimizedYarnParts?.(icon);
    parts.syncMinimizedYarnBall?.();
  }
  function restore() {
    parts.minimized = false;
    shell.classList.remove('is-minimized');
    parts.syncMinimizedYarnBall?.();
  }

  it('holds back the enter of a resting mouse, and replays it on the first real move', async () => {
    const opened = vi.fn();
    handle.addEventListener('pointerenter', opened);
    minimize();
    await Promise.resolve();
    handle.dispatchEvent(enterEvent());
    expect(opened).not.toHaveBeenCalled();
    // 鼠标没动（movement 0）也不算
    window.dispatchEvent(moveEvent(0, 0));
    expect(opened).not.toHaveBeenCalled();
    // 真的动了：鼠标还在球上，补那一下
    const hover = vi.spyOn(handle, 'matches').mockImplementation((sel: string) => sel === ':hover');
    window.dispatchEvent(moveEvent(3, 1));
    expect(opened).toHaveBeenCalledTimes(1);
    // 之后再进来是普通的移入，照常通过
    handle.dispatchEvent(enterEvent());
    expect(opened).toHaveBeenCalledTimes(2);
    hover.mockRestore();
    handle.removeEventListener('pointerenter', opened);
    restore();
  });

  it('lets an enter through when the mouse moved onto the ball', async () => {
    const opened = vi.fn();
    handle.addEventListener('pointerenter', opened);
    minimize();
    await Promise.resolve();
    window.dispatchEvent(moveEvent(5, 0));
    handle.dispatchEvent(enterEvent());
    expect(opened).toHaveBeenCalledTimes(1);
    handle.removeEventListener('pointerenter', opened);
    restore();
  });

  it('draws a vector tail next to the body, in the drawing colours', () => {
    minimize();
    const tail = shell.querySelector('svg.react-chat-minimized-tail');
    expect(tail).not.toBeNull();
    const paths = tail!.querySelectorAll('path');
    expect(paths).toHaveLength(3);
    const spec = (window as unknown as { NekoYarnBall: { SPEC: { color: { edge: string; fill: string } } } }).NekoYarnBall.SPEC;
    expect(paths[0].getAttribute('stroke')).toBe(spec.color.edge);
    expect(paths[1].getAttribute('stroke')).toBe(spec.color.fill);
    expect(shell.style.getPropertyValue('--neko-yarn-body-size')).not.toBe('');
    restore();
  });

  it('pins a copy of the ball in place for the bar to take over, and takes it away', () => {
    minimize();
    vi.spyOn(handle, 'getBoundingClientRect').mockReturnValue({ left: 100, top: 200, width: 51, height: 51, right: 151, bottom: 251, x: 100, y: 200, toJSON() {} } as DOMRect);
    const at = parts.pinMinimizedYarnGhost?.();
    expect(at).toEqual({ x: 125.5, y: 225.5 });
    const ghost = document.querySelector('.react-chat-minimized-ghost') as HTMLElement;
    expect(ghost).not.toBeNull();
    expect(ghost.style.left).toBe('100px');
    parts.releaseMinimizedYarnGhost?.();
    expect(document.querySelector('.react-chat-minimized-ghost')).toBeNull();
    restore();
  });

  it('leaves the turn of the playground ball to the physics when a reply wakes it', async () => {
    minimize();
    shell.setAttribute('data-neko-yarn-skin', 'playground');
    // 游乐场里球滚停在某个角度：旋转是物理写的
    icon.style.transform = 'rotate(0.7rad)';
    parts.pingMinimizedYarnBall?.();
    await new Promise((resolve) => setTimeout(resolve, 120));
    expect(icon.style.transform).toBe('rotate(0.7rad)');
    shell.setAttribute('data-neko-yarn-skin', 'yarn');
    restore();
  });

  it('aims the hover bubble at the visible body, not the middle of the 51px box', () => {
    const box = { left: 100, top: 200, width: 51, height: 51, right: 151, bottom: 251, x: 100, y: 200, toJSON() {} } as DOMRect;
    const rect = vi.spyOn(handle, 'getBoundingClientRect').mockReturnValue(box);
    const web = (window as unknown as { NekoYarnBall: { SPEC: { web: { bodyCenter: number[]; bodyVisible: number } } } }).NekoYarnBall.SPEC.web;
    minimize();
    const at = parts.getMinimizedBallAnchorRect!(handle);
    expect((at.left + at.right) / 2).toBeCloseTo(100 + web.bodyCenter[0], 5);
    expect((at.top + at.bottom) / 2).toBeCloseTo(200 + web.bodyCenter[1], 5);
    expect(at.right - at.left).toBeCloseTo(web.bodyVisible, 5);
    // 游乐场里的球撑满外框：照旧对着外框
    shell.setAttribute('data-neko-yarn-skin', 'playground');
    expect(parts.getMinimizedBallAnchorRect!(handle)).toBe(box);
    rect.mockRestore();
    restore();
  });
});
