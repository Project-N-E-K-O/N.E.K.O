// 防误触：鼠标没动之前，它底下换上来的东西不收点击。两种，用法不同：
//
// 硬挡（guardHard）：一次性工具点完抽屉收回、发送、选项出现、附件删到没有、抽屉翻页……
//   这些是「用户刚点了一下，鼠标底下的东西被换掉」。盖一块透明挡板：鼠标动过（超过 3px、过了 250ms）才撤；
//   撤之前点击全部吞掉，也没有悬停反应（挡板盖着，底下收不到悬停）。滚轮、按键、触屏、窗口失焦也会撤。
//
// 软挡（guardSoft）：她的全文收回这类「鼠标自己走开才发生」的变化。这时鼠标多半已经停在别的东西上准备点了，
//   那个东西没动过，不该把这一下吞掉。所以只记下此刻鼠标底下是哪个可点的东西：鼠标没动之前点它照常；
//   点到的要是换成了别的（原来的位置上落下来了别的东西），才拦。
//
// 两种挡都只管鼠标：触屏没有「鼠标停在那里」这回事。

type Point = { x: number; y: number };

export type CompactPointerGuardOptions = {
  // 鼠标在不在聊天条这一片上（不在就不用挡）
  isInScope: (point: Point) => boolean;
  // 软挡管哪些元素里的点击
  isSoftScopeTarget: (target: EventTarget | null) => boolean;
  onGuardChange?: (guarded: boolean) => void;
};

const SHIELD_CLASS = 'compact-pointer-shield';
const RELEASE_DISTANCE = 3;
const RELEASE_MIN_MS = 250;
const SWALLOWED_EVENTS = ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'click', 'dblclick', 'contextmenu'] as const;
const CLICKABLE_SELECTOR = 'button, [role="button"], a, textarea, input, .composer-attachment-card';

function clickableOf(target: EventTarget | null): Element | null {
  return target instanceof Element ? target.closest(CLICKABLE_SELECTOR) : null;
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
  let shield: HTMLDivElement | null = null;
  // 鼠标在 250ms 之内就已经移开过：到 250ms 时自己撤（之后鼠标停住不动，就不会再有 pointermove 来撤它）
  let releaseTimer: ReturnType<typeof setTimeout> | null = null;
  // 挡板盖着时鼠标最后在哪（定时器到点时用）
  let lastShieldPointer: Point | null = null;

  const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

  const ensureShield = () => {
    if (shield || typeof document === 'undefined' || !document.body) return shield;
    shield = document.createElement('div');
    shield.className = SHIELD_CLASS;
    shield.setAttribute('aria-hidden', 'true');
    shield.addEventListener('pointermove', (event) => {
      if (!hard) return;
      lastShieldPointer = { x: event.clientX, y: event.clientY };
      if (Math.hypot(event.clientX - hard.x, event.clientY - hard.y) <= RELEASE_DISTANCE) return;
      const waited = now() - hard.at;
      if (waited > RELEASE_MIN_MS) {
        release();
      } else if (!releaseTimer) {
        releaseTimer = setTimeout(() => {
          releaseTimer = null;
          // 到点时看鼠标最后停在哪：又回到原地（3px 以内）就还挡着，下一次移开再撤
          const at = lastShieldPointer;
          if (hard && at && Math.hypot(at.x - hard.x, at.y - hard.y) > RELEASE_DISTANCE) release();
        }, RELEASE_MIN_MS - waited + 1);
      }
    });
    SWALLOWED_EVENTS.forEach((type) => {
      shield?.addEventListener(type, (event) => {
        // 触屏的按下不算误触：直接撤掉挡板，让这一下落到底下
        if (type === 'pointerdown' && (event as PointerEvent).pointerType && (event as PointerEvent).pointerType !== 'mouse') {
          release();
          return;
        }
        event.preventDefault();
        event.stopPropagation();
      });
    });
    shield.addEventListener('wheel', () => release(), { passive: true });
    document.body.appendChild(shield);
    return shield;
  };

  const clearReleaseTimer = () => {
    if (releaseTimer) clearTimeout(releaseTimer);
    releaseTimer = null;
  };

  const release = () => {
    clearReleaseTimer();
    if (!hard) return;
    hard = null;
    shield?.classList.remove('is-on');
    options.onGuardChange?.(false);
  };

  const handlePointerMove = (event: PointerEvent) => {
    lastPointer = { x: event.clientX, y: event.clientY };
    lastPointerType = event.pointerType || 'mouse';
    if (soft && Math.hypot(event.clientX - soft.x, event.clientY - soft.y) > RELEASE_DISTANCE) soft = null;
  };
  const handleSoftClick = (event: Event) => {
    if (!soft) return;
    // 触屏、手写笔按下不算误触（软挡只管鼠标），原地点按又不会有 pointermove 来撤它：直接撤掉，这一下照常
    const pointerType = (event as PointerEvent).pointerType;
    if (event.type === 'pointerdown' && pointerType && pointerType !== 'mouse') {
      soft = null;
      return;
    }
    if (clickableOf(event.target) === soft.keep) return;
    if (!options.isSoftScopeTarget(event.target)) return;
    event.preventDefault();
    event.stopPropagation();
  };
  const handleKeyOrBlur = () => {
    release();
    soft = null;
  };

  if (typeof document !== 'undefined') {
    document.addEventListener('pointermove', handlePointerMove, true);
    SWALLOWED_EVENTS.forEach(type => document.addEventListener(type, handleSoftClick, true));
    document.addEventListener('keydown', handleKeyOrBlur, true);
  }
  if (typeof window !== 'undefined') window.addEventListener('blur', handleKeyOrBlur);

  const pointerReady = () => !!lastPointer && lastPointerType === 'mouse' && options.isInScope(lastPointer);

  return {
    guardHard(only) {
      if (!pointerReady() || !lastPointer) return;
      if (only && !only(lastPointer)) return;
      const el = ensureShield();
      if (!el) return;
      clearReleaseTimer();
      lastShieldPointer = null;
      hard = { x: lastPointer.x, y: lastPointer.y, at: now() };
      el.classList.add('is-on');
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
        SWALLOWED_EVENTS.forEach(type => document.removeEventListener(type, handleSoftClick, true));
        document.removeEventListener('keydown', handleKeyOrBlur, true);
      }
      if (typeof window !== 'undefined') window.removeEventListener('blur', handleKeyOrBlur);
      shield?.remove();
      shield = null;
    },
  };
}
