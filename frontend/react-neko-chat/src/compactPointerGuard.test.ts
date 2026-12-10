import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createCompactPointerGuard, treatDispatchedEventsAsUserInput, type CompactPointerGuard } from './compactPointerGuard';

// jsdom 没有 PointerEvent 的坐标构造：用 MouseEvent 带上 pointerType
function pointer(type: string, init: { x: number; y: number; pointerType?: string }) {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: init.x, clientY: init.y });
  Object.defineProperty(event, 'pointerType', { value: init.pointerType ?? 'mouse' });
  return event;
}

function click(target: Element, pointerType?: string) {
  const event = new MouseEvent('click', { bubbles: true, cancelable: true });
  if (pointerType) Object.defineProperty(event, 'pointerType', { value: pointerType });
  target.dispatchEvent(event);
  return event;
}

describe('compact pointer guard', () => {
  let guard: CompactPointerGuard;
  let scope: HTMLDivElement;
  let first: HTMLButtonElement;
  let second: HTMLButtonElement;
  let clicks: string[];
  let guardChanges: boolean[];
  let now = 1000;

  beforeEach(() => {
    now = 1000;
    vi.spyOn(performance, 'now').mockImplementation(() => now);
    scope = document.createElement('div');
    scope.className = 'scope';
    first = document.createElement('button');
    first.textContent = 'first';
    second = document.createElement('button');
    second.textContent = 'second';
    scope.append(first, second);
    document.body.appendChild(scope);
    clicks = [];
    guardChanges = [];
    first.addEventListener('click', () => clicks.push('first'));
    second.addEventListener('click', () => clicks.push('second'));
    guard = createCompactPointerGuard({
      isInScope: () => true,
      isSoftScopeTarget: target => target instanceof Element && !!target.closest('.scope'),
      onGuardChange: guarded => guardChanges.push(guarded),
    });
  });

  afterEach(() => {
    guard.dispose();
    scope.remove();
    vi.restoreAllMocks();
    Reflect.deleteProperty(document, 'elementFromPoint');
  });

  const moveMouse = (x: number, y: number, target: EventTarget = document.body) => {
    target.dispatchEvent(pointer('pointermove', { x, y }));
  };

  describe('hard guard (a one-shot tool or send swapped what is under the still mouse)', () => {
    it('only guards when the given check says the new thing is under the mouse', () => {
      moveMouse(100, 40);
      // 例如刚冒出来的选项：还没到鼠标底下就不挡
      guard.guardHard(({ y }) => y > 60);
      expect(guard.isGuarded()).toBe(false);
      expect(guardChanges).toEqual([]);
      guard.guardHard(({ y }) => y < 60);
      expect(guard.isGuarded()).toBe(true);
      expect(guardChanges).toEqual([true]);
    });

    it('lets go at 250ms when the mouse already moved away earlier and then stopped', () => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      try {
        moveMouse(100, 40);
        guard.guardHard();
        // 100ms 时就移开了 10px，然后停住不动：没有下一次 pointermove 了
        now += 100;
        document.body.dispatchEvent(pointer('pointermove', { x: 110, y: 40 }));
        expect(guard.isGuarded()).toBe(true);
        now += 160;
        vi.advanceTimersByTime(160);
        expect(guard.isGuarded()).toBe(false);
      } finally {
        vi.useRealTimers();
      }
    });

    it('keeps guarding when the mouse moved away within 250ms but came back to where it was', () => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      try {
        moveMouse(100, 40);
        guard.guardHard();
        now += 80;
        document.body.dispatchEvent(pointer('pointermove', { x: 110, y: 40 }));
        // 又回到原地附近（3px 以内）停住：到 250ms 也不撤，原地再点照样吞掉
        now += 60;
        vi.advanceTimersByTime(60);
        document.body.dispatchEvent(pointer('pointermove', { x: 101, y: 41 }));
        now += 200;
        vi.advanceTimersByTime(200);
        expect(guard.isGuarded()).toBe(true);
        expect(click(first).defaultPrevented).toBe(true);
      } finally {
        vi.useRealTimers();
      }
    });

    it('swallows a second click in place until the mouse really moves', () => {
      moveMouse(100, 40);
      guard.guardHard();
      expect(guard.isGuarded()).toBe(true);

      // 原地再点：落在换上来的东西上，按下和点击被吞掉；松开放过（吞它防不了误触，反而会让按着的拖动收不到结束）
      for (const type of ['pointerdown', 'mousedown']) {
        expect(first.dispatchEvent(pointer(type, { x: 100, y: 40 }))).toBe(false);
      }
      for (const type of ['pointerup', 'mouseup']) {
        expect(first.dispatchEvent(pointer(type, { x: 100, y: 40 }))).toBe(true);
      }
      const event = click(first);
      expect(event.defaultPrevented).toBe(true);
      expect(clicks).toEqual([]);

      // 抖一下（3px 以内）不撤
      now += 400;
      document.body.dispatchEvent(pointer('pointermove', { x: 102, y: 41 }));
      expect(guard.isGuarded()).toBe(true);

      // 真的移开了，撤掉；这以后点击照常
      document.body.dispatchEvent(pointer('pointermove', { x: 110, y: 40 }));
      expect(guard.isGuarded()).toBe(false);
      expect(guardChanges).toEqual([true, false]);
      click(first);
      expect(clicks).toEqual(['first']);
    });

    it('lets a release through while it guards, so a drag that was held down when it went up still ends', () => {
      const ends: string[] = [];
      const onEnd = (event: Event) => ends.push(event.type);
      document.addEventListener('pointerup', onEnd, true);
      document.addEventListener('mouseup', onEnd, true);
      try {
        moveMouse(100, 40);
        guard.guardHard();
        // 按着拖聊天条时选项冒出来、挡上了：松手照样送到 document 上等着结束拖动的监听
        first.dispatchEvent(pointer('pointerup', { x: 100, y: 40 }));
        first.dispatchEvent(pointer('mouseup', { x: 100, y: 40 }));
        expect(ends).toEqual(['pointerup', 'mouseup']);
        expect(guard.isGuarded()).toBe(true);
      } finally {
        document.removeEventListener('pointerup', onEnd, true);
        document.removeEventListener('mouseup', onEnd, true);
      }
    });

    it('leaves clicks that a script sends alone (el.click() is not the user pressing)', () => {
      moveMouse(100, 40);
      guard.guardHard();
      treatDispatchedEventsAsUserInput(false);
      try {
        // 新手引导用脚本点抽屉开关、input.click() 打开文件选择：照常触发
        first.click();
        expect(clicks).toEqual(['first']);
        expect(guard.isGuarded()).toBe(true);
      } finally {
        treatDispatchedEventsAsUserInput(true);
      }
      // 用户自己原地再点的那一下照旧拦
      expect(click(first).defaultPrevented).toBe(true);
      expect(clicks).toEqual(['first']);
    });

    it('swallows the mouse before anything listening on the document sees it, without covering the page', () => {
      // 页面里拖模型、头像这些挂在 document 的捕获阶段：鼠标那一下它们也收不到（和原来盖挡板时一样）
      const seen: string[] = [];
      const onDocument = (event: Event) => seen.push(event.type);
      document.addEventListener('pointerdown', onDocument, true);
      document.addEventListener('click', onDocument, true);
      try {
        moveMouse(100, 40);
        const before = document.body.childElementCount;
        guard.guardHard();
        // 不往页面上盖东西：手指、笔按下去碰到的就是底下的控件本身
        expect(document.body.childElementCount).toBe(before);
        first.dispatchEvent(pointer('pointerdown', { x: 100, y: 40 }));
        click(first);
        expect(seen).toEqual([]);
      } finally {
        document.removeEventListener('pointerdown', onDocument, true);
        document.removeEventListener('click', onDocument, true);
      }
    });

    it('does not release on a quick flick inside 250ms', () => {
      moveMouse(100, 40);
      guard.guardHard();
      now += 100;
      document.body.dispatchEvent(pointer('pointermove', { x: 140, y: 40 }));
      expect(guard.isGuarded()).toBe(true);
      now += 200;
      document.body.dispatchEvent(pointer('pointermove', { x: 141, y: 40 }));
      expect(guard.isGuarded()).toBe(false);
    });

    it.each(['touch', 'pen'])('lets the first %s press after a mouse-armed guard land on the control it touches', (pointerType) => {
      moveMouse(100, 40);
      guard.guardHard();
      // 手指 / 笔点另一个钮：按下、抬起、点击都落到它身上（不是被截在别处、要点第二下）
      const down = pointer('pointerdown', { x: 160, y: 40, pointerType });
      expect(second.dispatchEvent(down)).toBe(true);
      expect(guard.isGuarded()).toBe(false);
      expect(second.dispatchEvent(pointer('pointerup', { x: 160, y: 40, pointerType }))).toBe(true);
      expect(click(second, pointerType).defaultPrevented).toBe(false);
      expect(clicks).toEqual(['second']);
      expect(guardChanges).toEqual([true, false]);
    });

    it('never swallows a finger, even if the guard went up between its press and its click', () => {
      moveMouse(100, 40);
      guard.guardHard();
      // 手指按下抬起之后、点击之前挡板才布下（比如抬起时就换掉了底下的东西）：这一下的点击和补发的鼠标事件照样放过
      expect(click(second, 'touch').defaultPrevented).toBe(false);
      const compat = new MouseEvent('mousedown', { bubbles: true, cancelable: true });
      Object.defineProperty(compat, 'sourceCapabilities', { value: { firesTouchEvents: true } });
      expect(second.dispatchEvent(compat)).toBe(true);
      expect(clicks).toEqual(['second']);
      // 鼠标自己的那一下照旧拦
      expect(click(second).defaultPrevented).toBe(true);
      expect(clicks).toEqual(['second']);
    });

    it('releases on the wheel and on keys', () => {
      moveMouse(100, 40);
      guard.guardHard();
      first.dispatchEvent(new WheelEvent('wheel', { bubbles: true, deltaY: 40 }));
      expect(guard.isGuarded()).toBe(false);

      moveMouse(100, 40);
      guard.guardHard();
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab' }));
      expect(guard.isGuarded()).toBe(false);
    });

    it('does nothing for keyboard or touch users (no mouse parked over the bar)', () => {
      guard.guardHard();
      expect(guard.isGuarded()).toBe(false);
      document.body.dispatchEvent(pointer('pointermove', { x: 10, y: 10, pointerType: 'touch' }));
      guard.guardHard();
      expect(guard.isGuarded()).toBe(false);
    });
  });

  describe('soft guard (her full text folded back while the mouse waited on something)', () => {
    it('lets a click on the unmoved element through', () => {
      moveMouse(30, 20, first);
      Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => first });
      guard.guardSoft();

      const event = click(first);
      expect(event.defaultPrevented).toBe(false);
      expect(clicks).toEqual(['first']);
    });

    it('blocks only a different element that slid under the still mouse', () => {
      moveMouse(30, 20, first);
      Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => first });
      guard.guardSoft();

      const event = click(second);
      expect(event.defaultPrevented).toBe(true);
      expect(clicks).toEqual([]);

      // 鼠标真的动过以后就不拦了
      moveMouse(60, 20, second);
      click(second);
      expect(clicks).toEqual(['second']);
    });

    it('lets touch and pen taps through after a mouse-armed soft guard', () => {
      for (const pointerType of ['touch', 'pen']) {
        moveMouse(30, 20, first);
        Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => first });
        guard.guardSoft();
        clicks = [];
        // 换成手指 / 笔原地点另一个钮：按下、抬起、click 都照常
        const down = pointer('pointerdown', { x: 60, y: 20, pointerType });
        second.dispatchEvent(down);
        expect(down.defaultPrevented).toBe(false);
        const event = click(second);
        expect(event.defaultPrevented).toBe(false);
        expect(clicks).toEqual(['second']);
      }
      // 鼠标的按下照旧拦
      moveMouse(30, 20, first);
      guard.guardSoft();
      const mouseDown = pointer('pointerdown', { x: 30, y: 20, pointerType: 'mouse' });
      second.dispatchEvent(mouseDown);
      expect(mouseDown.defaultPrevented).toBe(true);
    });

    it('never puts up the hard guard', () => {
      moveMouse(30, 20, first);
      Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => first });
      guard.guardSoft();
      expect(guard.isGuarded()).toBe(false);
      expect(guardChanges).toEqual([]);
    });
  });
});
