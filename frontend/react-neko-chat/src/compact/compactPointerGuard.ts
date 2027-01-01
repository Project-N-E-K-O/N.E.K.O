// 防误触：鼠标没动之前，它底下换上来的东西不收点击。两种，用法不同：
//
// 硬挡（guardHard）：一次性工具点完抽屉收回、发送、选项出现、附件删到没有、抽屉翻页……
//   这些是「用户刚点了一下，鼠标底下的东西被换掉」。鼠标动过（超过 3px、过了 250ms）才撤；
//   撤之前鼠标的按下、点击全部吞掉：整页都算，在 window 的捕获阶段拦（比页面里挂在 document 上的监听都早，
//   拖模型、头像那些也收不到这一下）；条上的东西没有悬停的样子（onGuardChange 让宿主挂 data-compact-guarded，
//   样式表按它压掉悬停）。滚轮、按键、触屏、窗口失焦也会撤。
//   不盖整页的透明挡板：挡板会把手指、笔的那一下（按下、抬起、拖动、滑动）也截在自己身上，鼠标挡不该管它们。
//
// 软挡（guardSoft）：她的全文收回这类「鼠标自己走开才发生」的变化。这时鼠标多半已经停在别的东西上准备点了，
//   那个东西没动过，不该把这一下吞掉。所以只记下此刻鼠标底下是哪个可点的东西：鼠标没动之前点它照常；
//   点到的要是换成了别的（原来的位置上落下来了别的东西），才拦。
//
// 两种挡都只管鼠标：触屏没有「鼠标停在那里」这回事。手指、笔的事件不拦，按下时两种挡都撤。

type Point = { x: number; y: number };

export type CompactPointerGuardOptions = {
  // 鼠标在不在聊天条这一片上（不在就不用挡）
  isInScope: (point: Point) => boolean;
  // 软挡管哪些元素里的点击
  isSoftScopeTarget: (target: EventTarget | null) => boolean;
  // A multi-step prompt can opt into a new deliberate mouse press on its
  // own settled controls. Never unlock on an up or click from the prior step.
  allowFreshPress?: (target: EventTarget | null) => boolean;
  onGuardChange?: (guarded: boolean) => void;
};

const RELEASE_DISTANCE = 3;
const RELEASE_MIN_MS = 250;
// 只吞按下和点击：松开（pointerup / mouseup）放过。按下和点击已经吞了，按钮不会被触发；
// 松开要是也吞，按住时挡上的那一下拖动（指针被捕获的元素、document 上等松开的监听）就收不到结束，会粘在鼠标上
const SWALLOWED_EVENTS = ['pointerdown', 'mousedown', 'click', 'dblclick', 'contextmenu'] as const;
const CLICKABLE_SELECTOR = 'button, [role="button"], a, textarea, input, .composer-attachment-card';

function clickableOf(target: EventTarget | null): Element | null {
  return target instanceof Element ? target.closest(CLICKABLE_SELECTOR) : null;
}

// 防误触只管用户真按出来的事件。脚本派发的（el.click() 开抽屉、input.click() 选文件、新手引导点按钮）
// isTrusted 是 false，不归它管（原来盖挡板时这些直接发给目标，也不受影响）。
// jsdom 里派发的事件一律 isTrusted: false：测试用 treatDispatchedEventsAsUserInput(true) 把它们当成用户按的。
let dispatchedEventsCountAsUserInput = false;
export function treatDispatchedEventsAsUserInput(on: boolean) {
  dispatchedEventsCountAsUserInput = on;
}
function isUserInput(event: Event): boolean {
  return event.isTrusted || dispatchedEventsCountAsUserInput;
}

// 这一下是不是鼠标的：指针事件看 pointerType；手指点按补发的 mousedown / mouseup 带着 firesTouchEvents
function fromMouse(event: Event): boolean {
  const pointerType = (event as PointerEvent).pointerType;
  if (pointerType) return pointerType === 'mouse';
  const source = (event as MouseEvent & { sourceCapabilities?: { firesTouchEvents?: boolean } | null }).sourceCapabilities;
  return !source?.firesTouchEvents;
}

export type CompactPointerGuard = {
  // only：可选，只在鼠标此刻落在某个具体东西上时才挡（例如刚冒出来的选项），否则整个聊天条范围内都挡
  guardHard: (only?: (point: Point) => boolean) => void;
  guardSoft: () => void;
  release: () => void;
  isGuarded: () => boolean;
  dispose: () => void;
};

export function createCompactPointerGuard(options: CompactPointerGuardOptions): CompactPointerGuard {
  let lastPointer: Point | null = null;
  let lastPointerType = '';
  let hard: (Point & { at: number }) | null = null;
  let soft: (Point & { keep: Element | null }) | null = null;
  // 鼠标在 250ms 之内就已经移开过：到 250ms 时自己撤（之后鼠标停住不动，就不会再有 pointermove 来撤它）
  let releaseTimer: ReturnType<typeof setTimeout> | null = null;

  const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

  const clearReleaseTimer = () => {
    if (releaseTimer) clearTimeout(releaseTimer);
    releaseTimer = null;
  };

  const release = () => {
    clearReleaseTimer();
    if (!hard) return;
    hard = null;
    options.onGuardChange?.(false);
  };

  const handlePointerMove = (event: PointerEvent) => {
    lastPointer = { x: event.clientX, y: event.clientY };
    lastPointerType = event.pointerType || 'mouse';
    if (soft && Math.hypot(event.clientX - soft.x, event.clientY - soft.y) > RELEASE_DISTANCE) soft = null;
    if (!hard || lastPointerType !== 'mouse') return;
    if (Math.hypot(event.clientX - hard.x, event.clientY - hard.y) <= RELEASE_DISTANCE) return;
    const waited = now() - hard.at;
    if (waited > RELEASE_MIN_MS) {
      release();
    } else if (!releaseTimer) {
      releaseTimer = setTimeout(() => {
        releaseTimer = null;
        // 到点时看鼠标最后停在哪：又回到原地（3px 以内）就还挡着，下一次移开再撤
        const at = lastPointer;
        if (hard && at && Math.hypot(at.x - hard.x, at.y - hard.y) > RELEASE_DISTANCE) release();
      }, RELEASE_MIN_MS - waited + 1);
    }
  };
  const handleButtonEvent = (event: Event) => {
    if (!isUserInput(event)) return;
    if (!fromMouse(event)) {
      // 手指、笔不算误触（两种挡都只管鼠标），原地点按又不会有 pointermove 来撤：按下时撤掉，这一下照常
      if (event.type === 'pointerdown') {
        release();
        soft = null;
      }
      return;
    }
    if (hard && event.type === 'pointerdown' && (event as PointerEvent).button === 0 &&
        now() - hard.at >= RELEASE_MIN_MS && options.allowFreshPress?.(event.target)) release();
    if (hard) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    if (!soft) return;
    if (clickableOf(event.target) === soft.keep) return;
    if (!options.isSoftScopeTarget(event.target)) return;
    event.preventDefault();
    event.stopPropagation();
  };
  const handleKeyOrBlur = () => {
    release();
    soft = null;
  };
  const handleWheel = () => release();

  if (typeof document !== 'undefined') {
    document.addEventListener('pointermove', handlePointerMove, true);
    document.addEventListener('keydown', handleKeyOrBlur, true);
  }
  if (typeof window !== 'undefined') {
    SWALLOWED_EVENTS.forEach(type => window.addEventListener(type, handleButtonEvent, true));
    window.addEventListener('wheel', handleWheel, { capture: true, passive: true });
    window.addEventListener('blur', handleKeyOrBlur);
  }

  const pointerReady = () => !!lastPointer && lastPointerType === 'mouse' && options.isInScope(lastPointer);

  return {
    guardHard(only) {
      if (!pointerReady() || !lastPointer) return;
      if (only && !only(lastPointer)) return;
      clearReleaseTimer();
      hard = { x: lastPointer.x, y: lastPointer.y, at: now() };
      options.onGuardChange?.(true);
    },
    guardSoft() {
      if (!pointerReady() || !lastPointer || typeof document === 'undefined') return;
      const under = typeof document.elementFromPoint === 'function'
        ? document.elementFromPoint(lastPointer.x, lastPointer.y)
        : null;
      soft = { x: lastPointer.x, y: lastPointer.y, keep: clickableOf(under) };
    },
    release,
    isGuarded: () => !!hard,
    dispose() {
      release();
      soft = null;
      if (typeof document !== 'undefined') {
        document.removeEventListener('pointermove', handlePointerMove, true);
        document.removeEventListener('keydown', handleKeyOrBlur, true);
      }
      if (typeof window !== 'undefined') {
        SWALLOWED_EVENTS.forEach(type => window.removeEventListener(type, handleButtonEvent, true));
        window.removeEventListener('wheel', handleWheel, { capture: true });
        window.removeEventListener('blur', handleKeyOrBlur);
      }
    },
  };
}
