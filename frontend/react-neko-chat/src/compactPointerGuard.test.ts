import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createCompactPointerGuard, type CompactPointerGuard } from './compactPointerGuard';
import chatStyles from './styles.css?raw';

// jsdom 没有 PointerEvent 的坐标构造：用 MouseEvent 带上 pointerType
function pointer(type: string, init: { x: number; y: number; pointerType?: string }) {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: init.x, clientY: init.y });
  Object.defineProperty(event, 'pointerType', { value: init.pointerType ?? 'mouse' });
  return event;
}

function click(target: Element) {
  const event = new MouseEvent('click', { bubbles: true, cancelable: true });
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
  const shield = () => document.body.querySelector('.compact-pointer-shield') as HTMLDivElement;

  describe('hard guard (a one-shot tool or send swapped what is under the still mouse)', () => {
    it('only shields when the given check says the new thing is under the mouse', () => {
      moveMouse(100, 40);
      // 例如刚冒出来的选项：还没到鼠标底下就不挡
      guard.guardHard(({ y }) => y > 60);
      expect(guard.isGuarded()).toBe(false);
      expect(document.body.querySelector('.compact-pointer-shield.is-on')).toBeNull();
      guard.guardHard(({ y }) => y < 60);
      expect(guard.isGuarded()).toBe(true);
      expect(shield()).toHaveClass('is-on');
    });

    it('lets go at 250ms when the mouse already moved away earlier and then stopped', () => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      try {
        moveMouse(100, 40);
        guard.guardHard();
        // 100ms 时就移开了 10px，然后停住不动：没有下一次 pointermove 了
        now += 100;
        shield().dispatchEvent(pointer('pointermove', { x: 110, y: 40 }));
        expect(guard.isGuarded()).toBe(true);
        now += 160;
        vi.advanceTimersByTime(160);
        expect(guard.isGuarded()).toBe(false);
        expect(shield()).not.toHaveClass('is-on');
      } finally {
        vi.useRealTimers();
      }
    });

    it('keeps shielding when the mouse moved away within 250ms but came back to where it was', () => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      try {
        moveMouse(100, 40);
        guard.guardHard();
        now += 80;
        shield().dispatchEvent(pointer('pointermove', { x: 110, y: 40 }));
        // 又回到原地附近（3px 以内）停住：到 250ms 也不撤，原地再点照样吞掉
        now += 60;
        vi.advanceTimersByTime(60);
        shield().dispatchEvent(pointer('pointermove', { x: 101, y: 41 }));
        now += 200;
        vi.advanceTimersByTime(200);
        expect(guard.isGuarded()).toBe(true);
        expect(click(shield()).defaultPrevented).toBe(true);
      } finally {
        vi.useRealTimers();
      }
    });

    it('swallows a second click in place until the mouse really moves', () => {
      moveMouse(100, 40);
      guard.guardHard();
      expect(guard.isGuarded()).toBe(true);
      expect(shield()).toHaveClass('is-on');

      // 原地再点：落在挡板上，被吞掉
      const event = click(shield());
      expect(event.defaultPrevented).toBe(true);
      expect(clicks).toEqual([]);

      // 抖一下（3px 以内）不撤
      now += 400;
      shield().dispatchEvent(pointer('pointermove', { x: 102, y: 41 }));
      expect(guard.isGuarded()).toBe(true);

      // 真的移开了，撤掉
      shield().dispatchEvent(pointer('pointermove', { x: 110, y: 40 }));
      expect(guard.isGuarded()).toBe(false);
      expect(shield()).not.toHaveClass('is-on');
      expect(guardChanges).toEqual([true, false]);
    });

    it('covers the whole viewport only while on (the still mouse lands on the shield, not on what slid in)', () => {
      const rule = chatStyles.match(/\.compact-pointer-shield\s*\{[^}]*\}/)?.[0] ?? '';
      expect(rule).toContain('position: fixed;');
      expect(rule).toContain('inset: 0;');
      expect(rule).toContain('display: none;');
      expect(chatStyles).toMatch(/\.compact-pointer-shield\.is-on\s*\{\s*display: block;/);
    });

    it('does not release on a quick flick inside 250ms', () => {
      moveMouse(100, 40);
      guard.guardHard();
      now += 100;
      shield().dispatchEvent(pointer('pointermove', { x: 140, y: 40 }));
      expect(guard.isGuarded()).toBe(true);
      now += 200;
      shield().dispatchEvent(pointer('pointermove', { x: 141, y: 40 }));
      expect(guard.isGuarded()).toBe(false);
    });

    it('lets touch presses through and releases on keys', () => {
      moveMouse(100, 40);
      guard.guardHard();
      const touchDown = pointer('pointerdown', { x: 100, y: 40, pointerType: 'touch' });
      shield().dispatchEvent(touchDown);
      expect(touchDown.defaultPrevented).toBe(false);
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

    it('never puts up the hard shield', () => {
      moveMouse(30, 20, first);
      Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => first });
      guard.guardSoft();
      expect(guard.isGuarded()).toBe(false);
      expect(shield()).toBeNull();
    });
  });
});
