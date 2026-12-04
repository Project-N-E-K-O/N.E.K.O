/**
 * Jelly press controller — slim port of the Lens JellyController
 * (design-systems/lens/lab/design-system/internal/jelly.js).
 *
 * Only the `press` gesture mode is kept: a lens inside a native scroller
 * responds elastically (spring-follow the press offset, bow its SDF, grow
 * thickness) without ever capturing the pointer, so scrolling, text
 * selection and input focus stay fully native.
 */

import { Spring, clamp, jellyMatrix } from './jelly-physics';
import type { GlassRenderer, MotionSource, OpticMotion } from './renderer';

interface PressBody {
  element: HTMLElement;
  x: Spring;
  y: Spring;
  press: Spring;
  stretch: Spring;
  bendX: Spring;
  bendY: Spring;
  angle: number;
  held: boolean;
  optical: OpticMotion;
  /** Removes this element's pointerdown listener on unregister. */
  listeners: AbortController;
}

export class JellyPressController implements MotionSource {
  private renderer: GlassRenderer | null;
  private intensity: number;
  private bodies = new Map<HTMLElement, PressBody>();
  private frame = 0;
  private last = 0;
  private gesture: { body: PressBody; id: number; startX: number; startY: number } | null = null;
  private reduced: boolean;
  private motionQuery: MediaQueryList;
  private destroyed = false;
  private abort = new AbortController();

  constructor(renderer: GlassRenderer | null, { intensity = 0.7 } = {}) {
    this.renderer = renderer;
    this.intensity = intensity;
    this.motionQuery = matchMedia('(prefers-reduced-motion: reduce)');
    this.reduced = this.motionQuery.matches;
    const signal = this.abort.signal;
    window.addEventListener('pointermove', e => this.move(e), { signal, passive: true });
    window.addEventListener('pointerup', e => this.release(e), { signal, passive: true });
    // pointercancel keeps the elastic return animation (Lens releases like
    // pointerup here; only tab-blur/hidden snap the springs).
    window.addEventListener('pointercancel', e => this.release(e), { signal, passive: true });
    window.addEventListener('blur', () => this.cancel(), { signal });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) this.cancel(true);
    }, { signal });
    this.motionQuery.addEventListener('change', () => {
      this.reduced = this.motionQuery.matches;
      if (this.reduced) this.cancel(true);
      else this.wake();
    }, { signal });
  }

  register(element: HTMLElement): void {
    if (this.bodies.has(element)) return;
    const body: PressBody = {
      element,
      x: new Spring(),
      y: new Spring(),
      press: new Spring(),
      stretch: new Spring(),
      bendX: new Spring(),
      bendY: new Spring(),
      angle: 0,
      held: false,
      optical: { bend: [0, 0], pressure: 0, energy: 0 },
      listeners: new AbortController(),
    };
    this.bodies.set(element, body);
    element.dataset.nekoJelly = 'press';
    element.style.setProperty('--jelly-matrix', 'matrix(1,0,0,1,0,0)');
    element.addEventListener('pointerdown', e => this.grab(body, e), { signal: body.listeners.signal, passive: true });
    this.renderer?.invalidate();
  }

  unregister(element: HTMLElement): void {
    const body = this.bodies.get(element);
    if (!body) return;
    body.listeners.abort();
    this.bodies.delete(element);
    delete element.dataset.nekoJelly;
    element.style.removeProperty('--jelly-matrix');
    delete element.dataset.held;
    element.style.removeProperty('--glass-selection');
    this.renderer?.invalidate();
    if (this.gesture?.body === body) this.gesture = null;
  }

  private grab(body: PressBody, e: PointerEvent): void {
    if (e.button !== 0 || !e.isPrimary || this.gesture) return;
    // Disabled controls are never grabbable (matches Lens jelly.js).
    if (e.target instanceof Element && e.target.closest('[disabled], [aria-disabled="true"]')) return;
    // A lens never steals the gesture from interactive controls inside it.
    const interactive = e.target instanceof Element
      ? e.target.closest('button,input,textarea,select,a,[role=slider],[data-neko-jelly]')
      : null;
    if (interactive && interactive !== body.element) return;
    this.gesture = { body, id: e.pointerId, startX: e.clientX, startY: e.clientY };
    body.held = true;
    body.element.dataset.held = 'true';
    // Lens' optics controller raises --glass-selection while a surface is
    // engaged; the renderer mixes it into uAccent for a subtle state light.
    body.element.style.setProperty('--glass-selection', '0.6');
    body.press.target = 1;
    this.wake();
  }

  private move(e: PointerEvent): void {
    const g = this.gesture;
    if (!g || g.id !== e.pointerId) return;
    const dx = e.clientX - g.startX;
    const dy = e.clientY - g.startY;
    // A lens in a native scroller responds elastically without capturing its pan.
    g.body.x.target = clamp(dx * 0.12, -5, 5);
    g.body.y.target = clamp(dy * 0.12, -5, 5);
    this.wake();
  }

  private release(e: PointerEvent | null, cancelled = false): void {
    const g = this.gesture;
    if (!g || (e && g.id !== e.pointerId)) return;
    this.gesture = null;
    const b = g.body;
    b.held = false;
    delete b.element.dataset.held;
    b.element.style.removeProperty('--glass-selection');
    b.press.target = 0;
    if (cancelled) b.x.snap(0), b.y.snap(0);
    b.x.target = 0;
    b.y.target = 0;
    this.wake();
  }

  optics(element: Element): OpticMotion {
    return this.bodies.get(element as HTMLElement)?.optical ?? { bend: [0, 0], pressure: 0, energy: 0 };
  }

  cancel(snap = false): void {
    this.release(null, snap);
    for (const b of this.bodies.values()) {
      // Lens' default cancel releases targets and lets the springs settle
      // naturally — snap only on hard cancel (window hidden).
      b.x.target = 0;
      b.y.target = 0;
      b.press.target = 0;
      b.stretch.target = 0;
      b.bendX.target = 0;
      b.bendY.target = 0;
      if (snap) {
        for (const key of ['x', 'y', 'press', 'stretch', 'bendX', 'bendY'] as const) {
          b[key].snap(0);
        }
      }
    }
    this.wake();
  }

  pulse(element: HTMLElement, amount = 0.45): void {
    const b = this.bodies.get(element);
    if (!b) return;
    b.press.velocity = clamp(b.press.velocity + amount * 8, -4, 4);
    b.stretch.velocity = clamp(b.stretch.velocity + amount * 1.2, -1.5, 1.5);
    this.wake();
  }

  private wake(): void {
    if (!this.frame && !this.destroyed) this.frame = requestAnimationFrame(now => this.tick(now));
  }

  private tick(now: number): void {
    this.frame = 0;
    const dt = this.last ? Math.min((now - this.last) / 1000, 0.05) : 1 / 60;
    this.last = now;
    const amount = this.intensity * (this.reduced ? 0.65 : 1);
    let moving = false;
    for (const b of this.bodies.values()) {
      if (!b.element.getClientRects().length && !b.held) {
        // A lens hidden mid-release must not freeze in its dragged pose:
        // settle it to rest so it is clean whenever it reappears. A held
        // gesture keeps its state — the pointer is still down.
        if (!b.held) {
          for (const key of ['x', 'y', 'press', 'stretch', 'bendX', 'bendY'] as const) {
            b[key].snap(0);
          }
          const rest = jellyMatrix(0, 0, 1);
          b.element.style.setProperty(
            '--jelly-matrix',
            `matrix(${rest.map(v => v.toFixed(5)).join(',')},0.000,0.000)`,
          );
          b.optical = { bend: [0, 0], pressure: 0, energy: 0 };
        }
        continue;
      }
      const damping = this.reduced ? 34 : b.held ? 22 : 17;
      b.x.step(dt, 260, damping);
      b.y.step(dt, 260, damping);
      b.press.step(dt, 310, this.reduced ? 32 : 18);
      const speed = Math.hypot(b.x.velocity, b.y.velocity);
      if (speed > 16) b.angle = Math.atan2(b.y.velocity, b.x.velocity);
      const normalized = Math.min(speed / 2400, 0.25);
      b.stretch.target = normalized * amount;
      b.stretch.step(dt, 230, this.reduced ? 30 : 15);
      // Opposite edges trail at different speeds; the shader deforms its SDF.
      b.bendX.target = clamp((b.x.target - b.x.value) * 0.12, -11, 11) * amount;
      b.bendY.target = clamp((b.y.target - b.y.value) * 0.12, -11, 11) * amount;
      b.bendX.step(dt, 190, this.reduced ? 28 : 14);
      b.bendY.step(dt, 190, this.reduced ? 28 : 14);
      const pressure = clamp(b.press.value, 0, 1.16);
      const lift = 1 + pressure * amount * 0.035;
      const m = jellyMatrix(b.stretch.value, b.angle, lift);
      b.element.style.setProperty(
        '--jelly-matrix',
        `matrix(${m.map(v => v.toFixed(5)).join(',')},${b.x.value.toFixed(3)},${b.y.value.toFixed(3)})`,
      );
      b.optical = {
        bend: [b.bendX.value, b.bendY.value],
        pressure,
        energy: Math.abs(b.stretch.value) + Math.hypot(b.bendX.value, b.bendY.value) * 0.015,
      };
      const active = (['x', 'y', 'press', 'stretch', 'bendX', 'bendY'] as const).some(key => b[key].moving);
      moving ||= active;
    }
    this.renderer?.invalidate(0, false);
    if (moving) this.wake();
    else this.last = 0;
  }

  destroy(): void {
    this.destroyed = true;
    cancelAnimationFrame(this.frame);
    this.abort.abort();
    for (const element of [...this.bodies.keys()]) this.unregister(element);
  }
}
