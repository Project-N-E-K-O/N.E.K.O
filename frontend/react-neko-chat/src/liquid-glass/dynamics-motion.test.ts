/**
 * Dynamics & motion audit — N.E.K.O liquid-glass port vs Lens originals.
 *
 * Covers the dynamic-behaviour contract between the port and
 * .study-design-systems/lens/lab/design-system/internal/{renderer,jelly,jelly-physics}.js:
 *  - spring trajectory parity with a verbatim transliteration of the Lens spring,
 *  - jelly press/release trajectories (measured numbers, not just booleans),
 *  - renderer pointer smoothing (uPointer, lerp = 1-exp(-dt*13)),
 *  - uTime/uAnimate background wave + idle stop behaviour per scene,
 *  - reduced-motion behaviour, invalidation channels (scroll/mutation/pointer),
 *  - jelly → renderer integration (uBend response, render frames).
 *
 * jsdom has no WebGL, so GlassRenderer is exercised against a recording mock
 * GL context: every uniform* call is captured with the frame index, which is
 * exactly the evidence a dynamics audit needs.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { Spring, jellyMatrix } from './jelly-physics';
import { JellyPressController } from './jelly';
import { GlassRenderer } from './renderer';
import {
  createMockGL, installEnvironment, mockRect, pointerEvent, stubWebGL, RafDriver,
  type MediaState, type MockGL,
} from './test-support';

/* ------------------------------------------------------------------ *
 * Lens reference implementations — transliterated VERBATIM from
 * .study-design-systems/lens/lab/design-system/internal/jelly-physics.js
 * (jelly-physics.js:4-33) so parity is checked against the original math,
 * not against the port's own copy.
 * ------------------------------------------------------------------ */
class LensSpring {
  value = 0;
  velocity = 0;
  target = 0;
  constructor(value = 0) {
    this.value = value;
    this.target = value;
  }
  step(dt: number, stiffness = 220, damping = 20) {
    let remaining = Math.min(Math.max(dt, 0), 0.08);
    while (remaining > 0) {
      const h = Math.min(remaining, 1 / 180);
      this.velocity += ((this.target - this.value) * stiffness - this.velocity * damping) * h;
      this.value += this.velocity * h;
      remaining -= h;
    }
    if (Math.abs(this.velocity) < 0.025 && Math.abs(this.target - this.value) < 0.005) {
      this.value = this.target;
      this.velocity = 0;
    }
    return this.value;
  }
  get moving() {
    return Math.abs(this.velocity) > 0.025 || Math.abs(this.target - this.value) > 0.005;
  }
}
function lensJellyMatrix(stretch: number, angle: number, lift = 1): number[] {
  const along = 1 + Math.max(-0.2, Math.min(0.34, stretch));
  const across = 1 / along;
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  return [
    (along * c * c + across * s * s) * lift,
    (along - across) * c * s * lift,
    (along - across) * c * s * lift,
    (along * s * s + across * c * c) * lift,
  ];
}

/* ------------------------------------------------------------------ *
 * Test harness: rAF driver + recording mock GL2 + element rect mocks
 * ------------------------------------------------------------------ */
interface Harness {
  driver: RafDriver;
  mock: MockGL;
  stage: HTMLElement;
  canvas: HTMLCanvasElement;
  mqState: MediaState;
}

const cleanups: Array<() => void> = [];
const renderers: GlassRenderer[] = [];
afterEach(() => {
  for (const renderer of renderers.splice(0)) renderer.destroy();
  for (const fn of cleanups.splice(0)) { try { fn(); } catch { /* ignore */ } }
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function createRenderer(...args: ConstructorParameters<typeof GlassRenderer>): GlassRenderer {
  const renderer = new GlassRenderer(...args);
  renderers.push(renderer);
  return renderer;
}

function parseMatrix(el: HTMLElement): number[] {
  const value = el.style.getPropertyValue('--jelly-matrix') || '';
  const nums = value.replace(/^matrix\(|\)$/g, '').split(',').map(Number);
  return nums.length === 6 ? nums : [1, 0, 0, 1, 0, 0];
}

function series(h: { mock: MockGL }, kind: string, name: string): number[][] {
  return h.mock.events[kind].filter(e => e.name === name).map(e => e.args);
}

function flushMutations(): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, 0));
}

function createHarness({ loseContextExtension = true }: { loseContextExtension?: boolean } = {}): Harness {
  const { driver, mqState } = installEnvironment();
  const mock = createMockGL(driver, { loseContextExtension });
  stubWebGL(mock);
  const stage = document.createElement('div');
  const canvas = document.createElement('canvas');
  document.body.append(stage, canvas);
  mockRect(stage, 0, 0, 800, 600);
  cleanups.push(() => { stage.remove(); canvas.remove(); });
  return { driver, mock, stage, canvas, mqState };
}

function glassChild(stage: HTMLElement): HTMLElement {
  const el = document.createElement('div');
  el.dataset.glass = 'free';
  stage.append(el);
  mockRect(el, 100, 80, 200, 60);
  return el;
}

/* ================================================================== *
 * 1. Spring math parity with Lens (jelly-physics.js)
 * ================================================================== */
describe('jelly-physics parity with Lens jelly-physics.js', () => {
  it('Spring trajectory is bit-identical to the Lens reference across retargets', () => {
    const port = new Spring(0);
    const lens = new LensSpring(0);
    const portTrace: number[] = [];
    const lensTrace: number[] = [];
    for (let f = 0; f < 220; f++) {
      if (f === 10) { port.target = 5; lens.target = 5; }
      if (f === 70) { port.target = -3.5; lens.target = -3.5; }
      const dt = f === 0 ? 1 / 60 : 0.01667;
      portTrace.push(port.step(dt, 260, 22));
      lensTrace.push(lens.step(dt, 260, 22));
    }
    expect(portTrace).toEqual(lensTrace);
  });

  it('jellyMatrix output matches the Lens reference on a value grid', () => {
    for (const stretch of [-0.2, -0.05, 0, 0.18, 0.34]) {
      for (const angle of [0, 0.7, 1.5, 3.1]) {
        for (const lift of [1, 1.0245]) {
          expect(jellyMatrix(stretch, angle, lift)).toEqual(lensJellyMatrix(stretch, angle, lift));
        }
      }
    }
  });

  it('press spring (310/18) overshoots past 1 and settles exactly on target', () => {
    const press = new Spring(0);
    press.target = 1;
    const trace: number[] = [];
    for (let f = 0; f < 200; f++) trace.push(press.step(f === 0 ? 1 / 60 : 0.01667, 310, 18));
    const peak = Math.max(...trace);
    expect(peak).toBeGreaterThan(1.02); // underdamped jelly overshoot (Lens feel)
    expect(peak).toBeLessThanOrEqual(1.16); // the clamp pressure uses (jelly.ts:188)
    expect(trace[trace.length - 1]).toBe(1);
    expect(press.moving).toBe(false);
  });

  it('reference trajectory data (for the audit report)', () => {
    const press = new Spring(0);
    press.target = 1;
    const pressTrace: number[] = [];
    for (let f = 0; f < 60; f++) pressTrace.push(+press.step(f === 0 ? 1 / 60 : 0.01667, 310, 18).toFixed(4));
    const release = new Spring(0);
    release.snap(5);
    release.target = 0;
    const releaseTrace: number[] = [];
    for (let f = 0; f < 60; f++) releaseTrace.push(+release.step(f === 0 ? 1 / 60 : 0.01667, 260, 17).toFixed(4));
    // eslint-disable-next-line no-console
    console.log('press310/18[0..11]:', pressTrace.slice(0, 12).join(' '));
    // eslint-disable-next-line no-console
    console.log('release260/17[0..15]:', releaseTrace.slice(0, 16).join(' '));
    // release crosses zero and wobbles back — the elastic signature Lens tunes
    expect(Math.min(...releaseTrace)).toBeLessThan(-0.25);
    expect(releaseTrace[0]).toBeGreaterThan(4.5);
  });
});

/* ================================================================== *
 * 2. Jelly DOM gesture trajectories (measured --jelly-matrix output)
 * ================================================================== */
describe('jelly DOM press/release trajectory (spring evidence)', () => {
  function setupJelly({ reduced = false, intensity = 0.7 } = {}) {
    const { driver, mqState } = installEnvironment();
    if (reduced) mqState.matches = true;
    const stage = document.createElement('div');
    document.body.append(stage);
    const el = document.createElement('div');
    stage.append(el);
    mockRect(el, 80, 80, 200, 60);
    const renderer = { invalidate: vi.fn() } as unknown as GlassRenderer;
    const jelly = new JellyPressController(renderer, { intensity });
    jelly.register(el);
    cleanups.push(() => { jelly.destroy(); stage.remove(); });
    return { driver, jelly, el, mqState };
  }

  it('press + drag: translation follows clamp(dx*.12, ±5) with overshoot, settles at 5', () => {
    const { driver, el } = setupJelly();
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 145, 100) as Event); // dx=45 → 5.4 → clamp 5
    const xTrace: number[] = [];
    const scaleTrace: number[] = [];
    for (let i = 0; i < 200; i++) {
      driver.step();
      xTrace.push(parseMatrix(el)[4]);
      scaleTrace.push(parseMatrix(el)[0]);
    }
    expect(xTrace[xTrace.length - 1]).toBeCloseTo(5, 3); // settles exactly on the clamped target
    expect(Math.max(...xTrace)).toBeLessThanOrEqual(5.35); // spring overshoot, bounded
    expect(Math.max(...xTrace)).toBeGreaterThan(5); // underdamped wobble is present
    // matrix scale (lift) grows past 1 while pressed
    expect(Math.max(...scaleTrace)).toBeGreaterThan(1.001);
  });

  it('release: elastic return — never a snap, crosses zero, settles at exactly 0, loop stops', () => {
    const { driver, el } = setupJelly();
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 145, 100) as Event);
    for (let i = 0; i < 200; i++) driver.step();
    expect(parseMatrix(el)[4]).toBeCloseTo(5, 3);
    window.dispatchEvent(pointerEvent('pointerup', 145, 100) as Event);
    const trace: number[] = [];
    for (let i = 0; i < 200; i++) {
      driver.step();
      trace.push(parseMatrix(el)[4]);
    }
    expect(trace[0]).toBeGreaterThan(3); // first frame after release is NOT zero (no snap)
    const deltas = trace.slice(1).map((v, i) => Math.abs(v - trace[i]));
    expect(Math.max(...deltas)).toBeLessThan(2.0); // smooth per-frame motion (a snap would be 5)
    expect(Math.min(...trace)).toBeLessThan(-0.25); // overshoots past 0 and wobbles back
    expect(trace[trace.length - 1]).toBe(0);
    expect(el.style.getPropertyValue('--jelly-matrix')).toBe('matrix(1.00000,0.00000,0.00000,1.00000,0.000,0.000)');
    expect(driver.pending).toBe(0); // tick loop parked after settling
  });

  it('pointercancel keeps the elastic return animation (no snap) — Lens parity', () => {
    const { driver, el } = setupJelly();
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 145, 100) as Event);
    for (let i = 0; i < 200; i++) driver.step();
    window.dispatchEvent(pointerEvent('pointercancel', 145, 100) as Event);
    driver.step();
    expect(parseMatrix(el)[4]).toBeGreaterThan(3); // still elastic — cancel did not snap
    for (let i = 0; i < 200; i++) driver.step();
    expect(parseMatrix(el)[4]).toBe(0);
  });

  it('tab hidden snaps the springs immediately (hard cancel)', () => {
    const { driver, el } = setupJelly();
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 145, 100) as Event);
    for (let i = 0; i < 60; i++) driver.step();
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    cleanups.push(() => { delete (document as any).hidden; });
    document.dispatchEvent(new Event('visibilitychange'));
    driver.step();
    expect(parseMatrix(el)[4]).toBe(0); // snapped, not animated
  });

  it('reduced-motion softens the press to 65% amount (Lens parity) but keeps the gesture', () => {
    const normal = setupJelly();
    normal.el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    for (let i = 0; i < 200; i++) normal.driver.step();
    const normalScale = parseMatrix(normal.el)[0];

    const reduced = setupJelly({ reduced: true });
    reduced.el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    for (let i = 0; i < 200; i++) reduced.driver.step();
    const reducedScale = parseMatrix(reduced.el)[0];

    // lift = 1 + pressure * amount * 0.035; amount reduced → 0.65×
    expect(normalScale).toBeCloseTo(1 + 1 * 0.7 * 0.035, 3);
    expect(reducedScale).toBeCloseTo(1 + 1 * 0.7 * 0.65 * 0.035, 3);
    expect(reducedScale).toBeLessThan(normalScale);
  });

  it('reduced-motion changes at runtime snap the active spring and soften the next press', () => {
    const { driver, el, mqState } = setupJelly();
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    for (let i = 0; i < 20; i++) driver.step();
    expect(parseMatrix(el)[0]).toBeGreaterThan(1.01);

    mqState.setMatches(true);
    driver.step();
    expect(parseMatrix(el)[0]).toBeCloseTo(1, 5);

    window.dispatchEvent(pointerEvent('pointerup', 100, 100) as Event);
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 145, 100) as Event);
    for (let i = 0; i < 200; i++) driver.step();
    expect(parseMatrix(el)[0]).toBeCloseTo(1 + 0.7 * 0.65 * 0.035, 3);
  });

  it('grab is refused for interactive children (Lens parity: lens never steals the pointer)', () => {
    const { driver, el } = setupJelly();
    const button = document.createElement('button');
    el.append(button);
    button.dispatchEvent(pointerEvent('pointerdown', 110, 90) as Event);
    for (let i = 0; i < 30; i++) driver.step();
    expect(parseMatrix(el)[4]).toBe(0); // no gesture started — matrix never left identity
    expect(el.dataset.held).toBeUndefined();
    expect(driver.pending).toBe(0);
  });

  it('a second pointer cannot steer an active gesture (pointerId guard)', () => {
    const { driver, el } = setupJelly();
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    const second = new MouseEvent('pointermove', { clientX: 40, clientY: 40, button: 0 });
    Object.defineProperty(second, 'pointerId', { value: 7 });
    Object.defineProperty(second, 'isPrimary', { value: false });
    window.dispatchEvent(second);
    for (let i = 0; i < 60; i++) driver.step();
    expect(Math.abs(parseMatrix(el)[4])).toBeLessThanOrEqual(0.001); // second pointer ignored
  });

  it('a lens hidden mid-release settles to rest instead of freezing in its dragged pose', () => {
    const { driver, el } = setupJelly();
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 145, 100) as Event);
    for (let i = 0; i < 120; i++) driver.step();
    expect(parseMatrix(el)[4]).toBeGreaterThan(3); // dragged and deformed
    // The lens is removed from layout (virtualized away / display:none) and
    // the pointer comes up while it is gone — the pose must not persist.
    vi.spyOn(el, 'getClientRects').mockReturnValue([] as unknown as DOMRectList);
    window.dispatchEvent(pointerEvent('pointerup', 145, 100) as Event);
    driver.step();
    expect(parseMatrix(el)[4]).toBe(0);
    expect(el.style.getPropertyValue('--jelly-matrix')).toBe('matrix(1.00000,0.00000,0.00000,1.00000,0.000,0.000)');
    expect(driver.pending).toBe(0); // settled in one pass, loop parked
  });

  it('unregister removes the pointerdown listener — a re-dispatched grab never starts', () => {
    const { driver, jelly, el } = setupJelly();
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    for (let i = 0; i < 10; i++) driver.step();
    expect(parseMatrix(el)[0]).toBeGreaterThan(1); // gesture really started
    // Reset to a clean state, then unregister as the DOM teardown would.
    el.dispatchEvent(pointerEvent('pointerup', 100, 100) as Event);
    for (let i = 0; i < 250; i++) driver.step();
    expect(parseMatrix(el)[4]).toBe(0);
    jelly.unregister(el);
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event); // stale listener must be gone
    expect(el.dataset.held).toBeUndefined();
    expect(el.style.getPropertyValue('--glass-selection')).toBe('');
    expect(driver.pending).toBe(0);
    for (let i = 0; i < 30; i++) driver.step();
    expect(parseMatrix(el)[4]).toBe(0); // no new gesture — matrix never left identity
    expect(parseMatrix(el)[0]).toBe(1);
  });
});

/* ================================================================== *
 * 3. Renderer dynamics against the recording mock GL
 * ================================================================== */
describe('GlassRenderer dynamics (mock GL uniform capture)', () => {
  it('production mount enters the idle "theme" scene before the first frame', () => {
    const h = createHarness();
    const renderer = createRenderer(h.canvas, h.stage, {
      artwork: () => {},
      settings: { refraction: 0.9, dispersion: 0.65, blur: 0.24, dark: false },
    });
    // Mirror buildLiquidGlass: the renderer defaults to aurora, then the hook
    // enters the idle theme scene before registering/tagging glass surfaces.
    expect(renderer.settings.scene).toBe('aurora');
    renderer.setScene('theme');
    expect(renderer.settings.scene).toBe('theme');
    renderer.destroy();
  });

  it('uPointer smooths toward the raw pointer with lerp = 1-exp(-dt*13)', () => {
    const h = createHarness();
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1); // first frame renders with the ambient default pointer
    // Default ambient pointer: upper-left (0.25w, 0.85h).
    const first = series(h, 'lens', 'uPointer')[0];
    expect(first[0]).toBeCloseTo(800 * 0.25, 0);
    expect(first[1]).toBeCloseTo(600 * 0.85, 0);
    // The first real pointer event must snap, not sweep from the synthetic
    // ambient origin (CodeRabbit regression).
    h.stage.dispatchEvent(pointerEvent('pointermove', 600, 100) as Event);
    h.driver.steps(1);
    expect(series(h, 'lens', 'uPointer').slice(-1)[0]).toEqual([600, 500]);
    // A second event is smoothed normally toward its new target.
    h.stage.dispatchEvent(pointerEvent('pointermove', 400, 300) as Event);
    h.driver.steps(30);
    const pts = series(h, 'lens', 'uPointer');
    expect(pts.length).toBeGreaterThanOrEqual(25);
    const last = pts[pts.length - 1];
    expect(Math.abs(last[0] - 400)).toBeLessThan(2);
    expect(Math.abs(last[1] - 300)).toBeLessThan(2);
    // gap decay ratio ≈ exp(-13*dt) for steady 60fps frames (dt=16.67ms → 0.805)
    const gaps = pts.slice(2).map(p => Math.abs(400 - p[0])).filter(g => g > 0.01);
    for (let i = 1; i < gaps.length; i++) {
      const ratio = gaps[i] / gaps[i - 1];
      expect(ratio).toBeGreaterThan(0.75);
      expect(ratio).toBeLessThan(0.86);
    }
    renderer.destroy();
  });

  it('rescales raw and smoothed pointers when DPR changes without another pointer event', () => {
    const h = createHarness();
    vi.stubGlobal('devicePixelRatio', 1.75);
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);

    h.stage.dispatchEvent(pointerEvent('pointermove', 400, 300) as Event);
    expect(renderer.pointer).toEqual({ x: 700, y: 525 });
    expect(renderer.smoothPointer).toEqual({ x: 700, y: 525 });
    // Leave the raw target and smoothed highlight at different positions so
    // the resize must rescale both, not merely the next pointer event.
    h.stage.dispatchEvent(pointerEvent('pointermove', 200, 150) as Event);
    expect(renderer.pointer).toEqual({ x: 350, y: 787.5 });
    expect(renderer.smoothPointer).toEqual({ x: 700, y: 525 });

    vi.stubGlobal('devicePixelRatio', 1.25);
    window.dispatchEvent(new Event('resize'));
    expect(renderer.dpr).toBe(1.25);
    expect(renderer.pointer).toEqual({ x: 250, y: 562.5 });
    expect(renderer.smoothPointer).toEqual({ x: 500, y: 375 });

    // The rescaled highlight still interpolates toward the rescaled target at
    // the normal per-frame rate; DPR changes must not snap or stall smoothing.
    h.driver.steps(1);
    const lerp = 1 - Math.exp(-(1000 / 60) / 1000 * 13);
    const pointer = series(h, 'lens', 'uPointer').slice(-1)[0];
    expect(pointer[0]).toBeCloseTo(500 + (250 - 500) * lerp, 10);
    expect(pointer[1]).toBeCloseTo(375 + (562.5 - 375) * lerp, 10);
  });

  it('repaints scene artwork when DPR changes while rounded dimensions stay fixed', () => {
    const h = createHarness();
    vi.stubGlobal('devicePixelRatio', 1.25);
    mockRect(h.stage, 0, 0, 8, 8);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    const setScene = vi.spyOn(renderer, 'setScene');
    renderer.startGPU();
    expect(h.canvas.width).toBe(10);
    expect(h.canvas.height).toBe(10);
    expect(setScene).toHaveBeenCalledTimes(1);
    expect(setScene).toHaveBeenLastCalledWith('aurora');
    const textureAllocations = h.mock.textureAllocations.length;

    vi.stubGlobal('devicePixelRatio', 1.3);
    window.dispatchEvent(new Event('resize'));

    expect(renderer.dpr).toBe(1.3);
    expect(h.canvas.width).toBe(10);
    expect(h.canvas.height).toBe(10);
    expect(setScene).toHaveBeenCalledTimes(2);
    expect(setScene).toHaveBeenLastCalledWith('aurora');
    expect(h.mock.textureAllocations).toHaveLength(textureAllocations);
  });

  it('requires an active GPU lease before ResizeObserver resumes a zero-sized stage', () => {
    const h = createHarness({ loseContextExtension: false });
    let resizeObserver!: ResizeObserverCallback;
    let intersectionObserver!: IntersectionObserverCallback;
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: ResizeObserverCallback) { resizeObserver = callback; }
      observe() {}
      unobserve() {}
      disconnect() {}
    });
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback: IntersectionObserverCallback) { intersectionObserver = callback; }
      observe() {}
      unobserve() {}
      disconnect() {}
      takeRecords() { return []; }
    });
    mockRect(h.stage, 0, 0, 0, 0);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    const resume = vi.spyOn(renderer, 'resumeGPU');
    renderer.startGPU();
    expect(renderer.suspended).toBe(true);
    expect(h.canvas.hidden).toBe(true);
    expect(h.stage.classList.contains('neko-lg-fallback')).toBe(true);
    expect(h.driver.pending).toBe(0);

    mockRect(h.stage, 0, 0, 800, 600);
    resizeObserver([], {} as ResizeObserver);
    expect(resume).not.toHaveBeenCalled();
    expect(renderer.suspended).toBe(true);
    expect(h.canvas.hidden).toBe(true);

    intersectionObserver(
      [{ isIntersecting: true }] as unknown as IntersectionObserverEntry[],
      {} as IntersectionObserver,
    );
    expect(resume).toHaveBeenCalledTimes(1);
    expect(renderer.suspended).toBe(false);
    expect(h.canvas.hidden).toBe(false);
    expect(h.stage.classList.contains('neko-lg-fallback')).toBe(false);
    renderer.destroy();
  });

  it('scene "aurora" waves forever: uTime advances every frame and the loop never idles', () => {
    const h = createHarness();
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(60);
    const times = series(h, 'background', 'uTime').map(a => a[0]);
    expect(times.length).toBeGreaterThanOrEqual(60);
    for (let i = 1; i < times.length; i++) expect(times[i]).toBeGreaterThan(times[i - 1]);
    expect(times[times.length - 1]).toBeGreaterThan(0.9); // ~60fps × 16.67ms
    expect(h.driver.pending).toBe(1); // still scheduling — never idles (audit finding)
    expect(new Set(series(h, 'background', 'uAnimate').map(a => a[0]))).toEqual(new Set([1]));
    renderer.destroy();
  });

  it('scene "theme" idles: loop halts after the animatingUntil window and uTime freezes', () => {
    const h = createHarness();
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12); // 200ms > 150ms initial window
    expect(h.driver.pending).toBe(0);
    const frameCount = series(h, 'background', 'uTime').length;
    const frozenAt = series(h, 'background', 'uTime').map(a => a[0]).pop() as number;
    h.driver.steps(10);
    expect(series(h, 'background', 'uTime').length).toBe(frameCount); // no new frames
    // pointer activity wakes it again for its 220ms window
    h.stage.dispatchEvent(pointerEvent('pointermove', 400, 300) as Event);
    expect(h.driver.pending).toBe(1);
    h.driver.steps(3); // animate a few frames
    h.driver.steps(25); // ...then exhaust the 220ms wake window
    const after = series(h, 'background', 'uTime').map(a => a[0]);
    const animatedFrames = after.length - frameCount;
    expect(animatedFrames).toBeGreaterThanOrEqual(10); // ~220ms window at 60fps
    // uTime advanced for the wake frames (first frame gets the 0.05s-capped idle gap)
    // and then froze at the final value — no further growth below.
    expect(after[after.length - 1]).toBeGreaterThan(frozenAt + 0.15);
    h.driver.steps(5);
    expect(series(h, 'background', 'uTime').length).toBe(after.length); // still frozen
    expect(h.driver.pending).toBe(0);
    renderer.destroy();
  });

  it('reduced-motion: pointer jumps instantly, uAnimate=0, uTime frozen, loop stops at once', () => {
    const h = createHarness();
    glassChild(h.stage);
    h.mqState.matches = true;
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12); // drain the 150ms initial window under reduced motion
    expect(h.driver.pending).toBe(0);
    h.stage.dispatchEvent(pointerEvent('pointermove', 600, 100) as Event);
    expect(h.driver.pending).toBe(1); // one frame scheduled to show the moved pointer
    h.driver.steps(2);
    const pts = series(h, 'lens', 'uPointer');
    expect(pts.length).toBeGreaterThan(0);
    expect(pts[pts.length - 1][0]).toBe(600); // lerp = 1 — no smoothing at all
    expect(pts[pts.length - 1][1]).toBe(500);
    expect(new Set(series(h, 'background', 'uAnimate').map(a => a[0]))).toEqual(new Set([0]));
    const times = series(h, 'background', 'uTime').map(a => a[0]);
    expect(times.length).toBeGreaterThan(0);
    expect(times.every(v => v === 0)).toBe(true); // time never advances
    h.driver.steps(5);
    expect(h.driver.pending).toBe(0); // no animation loop under reduced motion
    renderer.destroy();
  });

  it('Lens optics channels stay idle for plain glass: uWaveTime=0, uAccent alpha=0, uOpticKind=0', () => {
    const h = createHarness();
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(20);
    const waves = series(h, 'lens', 'uWaveTime');
    expect(waves.length).toBeGreaterThan(0);
    expect(waves.every(a => a[0] === 0)).toBe(true);
    const accents = series(h, 'lens', 'uAccent');
    expect(accents.length).toBeGreaterThan(0);
    expect(accents.every(a => a[3] === 0)).toBe(true); // --glass-selection never set → no tint
    const kinds = series(h, 'lens', 'uOpticKind');
    expect(kinds.length).toBeGreaterThan(0);
    expect(kinds.every(a => a[0] === 0)).toBe(true);
    renderer.destroy();
  });

  it('a square lens (border-radius 0) renders uRadius 0 — no silent 24px rounding', () => {
    const h = createHarness();
    const el = glassChild(h.stage);
    el.style.borderTopLeftRadius = '0px'; // topbar / message-list are square on purpose
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(5);
    const radii = series(h, 'lens', 'uRadius').map(a => a[0]);
    expect(radii.length).toBeGreaterThan(0);
    expect(radii.every(v => v === 0)).toBe(true);
    renderer.destroy();
  });

  it('radius fallback: unparseable → 24, oversized → clamped to half-size', () => {
    const h = createHarness();
    const el = glassChild(h.stage); // 200×60: half-height clamp is 30
    el.style.borderTopLeftRadius = '40px';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(5);
    const radii = series(h, 'lens', 'uRadius').map(a => a[0]);
    expect(radii.length).toBeGreaterThan(0);
    expect(radii.every(v => v === 30)).toBe(true); // min(40, 200/2, 60/2) = 30
    renderer.destroy();
  });

  it('window translucency: --neko-chat-opacity-factor drives copy opacity and all redraw channels', async () => {
    const h = createHarness();
    glassChild(h.stage);
    cleanups.push(() => document.documentElement.style.removeProperty('--neko-chat-opacity-factor'));
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(3);
    expect(series(h, 'copy', 'uOpacity').length).toBeGreaterThanOrEqual(3);
    expect(series(h, 'copy', 'uOpacity').every(a => a[0] === 1)).toBe(true); // opaque default

    document.documentElement.style.setProperty('--neko-chat-opacity-factor', '0.6');
    window.dispatchEvent(new CustomEvent('neko-ui-opacity-changed', { detail: { name: 'chat', value: 30 } }));
    h.driver.steps(3);
    expect(series(h, 'copy', 'uOpacity').slice(-3).every(a => a[0] === 0.6)).toBe(true);

    // The preference range is 0..2; values above 1 must not be clamped away.
    document.documentElement.style.setProperty('--neko-chat-opacity-factor', '1.5');
    window.dispatchEvent(new StorageEvent('storage', { key: 'nekoChatOpacity', newValue: '75' }));
    expect(h.driver.pending).toBe(1);
    h.driver.steps(2);
    expect(series(h, 'copy', 'uOpacity').slice(-2).every(a => a[0] === 1.5)).toBe(true);

    // Cross-tab/theme-manager writes update the root style without a custom
    // event; the documentElement observer must notice and repaint on its own.
    document.documentElement.style.setProperty('--neko-chat-opacity-factor', '0.25');
    await flushMutations();
    expect(h.driver.pending).toBe(1);
    h.driver.steps(2);
    expect(series(h, 'copy', 'uOpacity').slice(-2).every(a => a[0] === 0.25)).toBe(true);
    renderer.destroy();
  });

  it('scroll wakes an idle scene and re-reads geometry; pointermove only repaints', () => {
    const h = createHarness();
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12); // drain the initial window
    expect(h.driver.pending).toBe(0);
    const readGeometry = vi.spyOn(
      renderer as unknown as { readGeometry(forceFull?: boolean): void },
      'readGeometry',
    );
    const scroller = document.createElement('div');
    h.stage.append(scroller);
    scroller.dispatchEvent(new Event('scroll')); // non-bubbling; must be caught via capture
    expect(renderer.rectDirty).toBe(true);
    expect(h.driver.pending).toBe(1);
    expect(readGeometry).not.toHaveBeenCalled();
    h.driver.steps(1);
    expect(readGeometry).toHaveBeenCalledTimes(1);
    expect(renderer.rectDirty).toBe(false);
    expect(h.driver.pending).toBe(0);
    h.stage.dispatchEvent(pointerEvent('pointermove', 300, 300) as Event);
    expect(renderer.rectDirty).toBe(false); // invalidate(220, false) — no geometry rescan flag
    expect(h.driver.pending).toBe(1);
    h.driver.steps(1);
    expect(readGeometry).toHaveBeenCalledTimes(1);
    renderer.destroy();
  });

  it('finite entry animations refresh cached geometry until they settle', () => {
    const h = createHarness();
    const el = glassChild(h.stage);
    el.style.animationDuration = '0.25s';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    expect(h.driver.pending).toBe(0);
    expect(series(h, 'lens', 'uBox').slice(-1)[0]?.[0]).toBe(100);

    mockRect(el, 140, 80, 200, 60);
    el.dispatchEvent(new Event('animationstart'));
    expect(renderer.rectDirty).toBe(true);
    h.driver.steps(1);
    expect(series(h, 'lens', 'uBox').slice(-1)[0]?.[0]).toBe(140);

    // No second DOM event: the next animation frame must still re-read the
    // moving rectangle instead of reusing the first frame's cached box.
    mockRect(el, 180, 80, 200, 60);
    h.driver.steps(1);
    expect(series(h, 'lens', 'uBox').slice(-1)[0]?.[0]).toBe(180);
    renderer.destroy();
  });

  it('finite entry animations force full geometry reads despite pending jelly targets', async () => {
    const h = createHarness();
    const moving = glassChild(h.stage);
    const animated = glassChild(h.stage);
    mockRect(animated, 420, 80, 200, 60);
    animated.style.animationDuration = '1s';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    await flushMutations(); // drain startup class mutations before the targeted update

    animated.dispatchEvent(new Event('animationstart'));
    h.driver.steps(1); // consume the animation start's initial full refresh
    mockRect(animated, 460, 90, 200, 60);
    moving.dataset.nekoJelly = 'press';
    moving.style.setProperty('--jelly-matrix', 'matrix(1.02,0,0,0.98,0,0)');
    await flushMutations();
    expect(renderer.fullGeometryDirty).toBe(false);

    const mark = h.mock.events.lens.length;
    h.driver.steps(1);
    const boxes = h.mock.events.lens.slice(mark).filter(event => event.name === 'uBox').map(event => event.args[0]);
    expect(boxes).toEqual([100, 460]); // animated lens cannot be omitted by targeted mode
    renderer.destroy();
  });

  it.each(['animationend', 'animationcancel'])('%s performs a final full geometry refresh', type => {
    const h = createHarness();
    const el = glassChild(h.stage);
    el.style.animationDuration = '1s';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    el.dispatchEvent(new Event('animationstart'));
    h.driver.steps(1);

    mockRect(el, 180, 80, 200, 60);
    el.dispatchEvent(new Event(type));
    expect(renderer.rectDirty).toBe(true);
    h.driver.steps(1);
    expect(series(h, 'lens', 'uBox').slice(-1)[0]?.[0]).toBe(180);
    renderer.destroy();
  });

  it('pointerdown extends the animation window by 650ms (Lens press wake)', () => {
    const h = createHarness();
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme'); // allow idle so the wake is observable
    h.driver.steps(12); // drain initial 150ms window
    expect(h.driver.pending).toBe(0);
    h.stage.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    expect(h.driver.pending).toBe(1);
    expect(renderer.animatingUntil).toBeGreaterThanOrEqual(h.driver.time + 649);
    expect(renderer.animatingUntil).toBeLessThanOrEqual(h.driver.time + 651);
    renderer.destroy();
  });

  it('subtree mutations (streaming bubbles) invalidate for 600ms', async () => {
    const h = createHarness();
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    expect(h.driver.pending).toBe(0);
    h.stage.appendChild(document.createElement('div'));
    await new Promise(resolve => setTimeout(resolve, 0)); // MutationObserver microtask
    expect(h.driver.pending).toBe(1);
    expect(renderer.animatingUntil).toBeGreaterThanOrEqual(h.driver.time + 590);
    expect(renderer.animatingUntil).toBeLessThanOrEqual(h.driver.time + 610);
    renderer.destroy();
  });

  it('jelly motion drives renderer frames and uBend deforms then decays (integration)', () => {
    const h = createHarness();
    const el = glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12); // settle to idle
    const jelly = new JellyPressController(renderer, { intensity: 0.7 });
    renderer.setMotionSource(jelly);
    jelly.register(el);
    cleanups.push(() => jelly.destroy());

    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 160, 100) as Event); // dx=60
    h.driver.steps(8);
    const bends = series(h, 'lens', 'uBend');
    expect(bends.length).toBeGreaterThan(0);
    expect(Math.max(...bends.map(b => Math.abs(b[0])))).toBeGreaterThan(0.05); // SDF bow active
    const pressures = series(h, 'lens', 'uPressure');
    expect(Math.max(...pressures.map(p => p[0]))).toBeGreaterThan(0.1);
    expect(h.mock.backgroundDraws()).toBeGreaterThan(0);
    expect(h.mock.copyDraws()).toBeGreaterThan(0);
    expect(h.mock.lensDraws()).toBeGreaterThan(0); // all passes actually drew while jelly moved

    window.dispatchEvent(pointerEvent('pointerup', 160, 100) as Event);
    h.driver.steps(200);
    const lastBend = series(h, 'lens', 'uBend').pop() as number[];
    expect(Math.abs(lastBend[0])).toBeLessThan(1e-6);
    expect(Math.abs(lastBend[1])).toBeLessThan(1e-6);
    // scene 'theme': everything settled → renderer idles again
    expect(h.driver.pending).toBe(0);
    renderer.destroy();
  });

  it('reduced-motion keeps WebGL jelly optics undeformed even while the CSS spring is active', () => {
    const h = createHarness();
    h.mqState.matches = true;
    const el = glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    const jelly = new JellyPressController(renderer, { intensity: 0.7 });
    renderer.setMotionSource(jelly);
    jelly.register(el);
    cleanups.push(() => jelly.destroy());

    const mark = h.mock.events.lens.length;
    el.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 160, 100) as Event);
    h.driver.steps(8);
    const optical = jelly.optics(el);
    expect(Math.abs(optical.bend[0]) + Math.abs(optical.bend[1]) + Math.abs(optical.pressure)).toBeGreaterThan(0);
    const bends = h.mock.events.lens.slice(mark).filter(event => event.name === 'uBend').map(event => event.args);
    const pressures = h.mock.events.lens.slice(mark).filter(event => event.name === 'uPressure').map(event => event.args);
    const energies = h.mock.events.lens.slice(mark).filter(event => event.name === 'uEnergy').map(event => event.args);
    const opticKinds = h.mock.events.lens.slice(mark).filter(event => event.name === 'uOptic').map(event => event.args);
    expect(bends.length).toBeGreaterThan(0);
    expect(bends.every(args => args[0] === 0 && args[1] === 0)).toBe(true);
    expect(pressures.every(args => args[0] === 0)).toBe(true);
    expect(energies.every(args => args[0] === 0)).toBe(true);
    expect(opticKinds.length).toBeGreaterThan(0);
    expect(opticKinds.every(args => args[2] === 0)).toBe(true);
    renderer.destroy();
  });
});

/* ================================================================== *
 * 5. Semantic glass: streaming fills, completions, pulses
 *    (uOpticKind=1 progress glass + uFlow + uWaveTime routing)
 * ================================================================== */
describe('semantic glass: streaming fills, completion flash, fresh-bubble pulse', () => {
  async function settle(): Promise<void> {
    // jsdom delivers MutationObserver records at the microtask checkpoint;
    // one macrotask turn covers both delivery orders.
    await new Promise(resolve => setTimeout(resolve, 0));
  }

  /** Lens uniform events recorded AFTER a baseline mark (the pre-mutation
   * frames legitimately show optics off — they must not pollute assertions). */
  function seriesSince(h: { mock: MockGL }, baseline: number, name: string): number[][] {
    return h.mock.events.lens.slice(baseline).filter(e => e.name === name).map(e => e.args);
  }

  it('a streaming bubble becomes progress glass: uOpticKind=1, sloshing fill, uWaveTime advances, theme never idles', async () => {
    const h = createHarness();
    const bubble = glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12); // drain the initial window → idle
    expect(h.driver.pending).toBe(0);

    const mark = h.mock.events.lens.length;
    bubble.dataset.messageStatus = 'streaming';
    await settle(); // observer: attribute change → invalidate(600)
    expect(h.driver.pending).toBe(1);
    h.driver.steps(30);

    const kinds = seriesSince(h, mark, 'uOpticKind');
    expect(kinds.length).toBeGreaterThan(0);
    expect(kinds.every(a => a[0] === 1)).toBe(true);
    // Indeterminate fill: the liquid level breathes, never fakes a percentage.
    const levels = seriesSince(h, mark, 'uOptic').map(a => a[0]);
    expect(levels.length).toBeGreaterThan(0);
    expect(levels.every(v => v > 0.25 && v < 0.75)).toBe(true);
    // No pulse here (the element existed before the renderer) → flow stays off.
    expect(seriesSince(h, mark, 'uFlow').every(a => a[0] === -1)).toBe(true);
    // Default fill-light colour until a theme overrides --lg-emission.
    expect(seriesSince(h, mark, 'uEmission').every(a => a[0] === 0.32 && a[1] === 0.73 && a[2] === 0.51)).toBe(true);

    // The semantic clock runs and the pump keeps itself alive far past any
    // invalidate window: streaming is animation, even in the idle theme scene.
    const wave = seriesSince(h, mark, 'uWaveTime').map(a => a[0]);
    expect(wave[wave.length - 1]).toBeGreaterThan(0.1);
    h.driver.steps(120); // 2s more
    expect(h.driver.pending).toBe(1);
    const wave2 = seriesSince(h, mark, 'uWaveTime').map(a => a[0]);
    expect(wave2[wave2.length - 1]).toBeGreaterThan(wave[wave.length - 1] + 1);
    renderer.destroy();
  });

  it('row-level data-message-status works too: completion fills the vessel to full and sweeps one flow pulse', async () => {
    const h = createHarness();
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    expect(h.driver.pending).toBe(0);

    // Real DOM shape: the status lives on the row, the glass on the bubble.
    const mark = h.mock.events.lens.length;
    const row = document.createElement('article');
    row.dataset.messageStatus = 'streaming';
    const bubble = document.createElement('div');
    bubble.className = 'message-bubble';
    bubble.dataset.glass = 'free';
    row.append(bubble);
    h.stage.append(row);
    mockRect(bubble, 100, 80, 200, 60);
    await settle();
    h.driver.steps(30);
    const streamingKinds = seriesSince(h, mark, 'uOpticKind');
    expect(streamingKinds.length).toBeGreaterThan(0);
    expect(streamingKinds.every(a => a[0] === 1)).toBe(true); // via closest()

    const fillMark = h.mock.events.lens.length;
    row.dataset.messageStatus = 'sent'; // React flips the attribute
    await settle();
    h.driver.steps(70); // completion ramp is 900ms — run it out fully
    // Completion: the fill ramps to full and one flow pulse sweeps the rim.
    const fills = seriesSince(h, fillMark, 'uOptic').map(a => a[0]);
    expect(Math.max(...fills)).toBeGreaterThan(0.9);
    const flows = seriesSince(h, fillMark, 'uFlow').map(a => a[0]);
    expect(Math.max(...flows)).toBeGreaterThan(0.5);

    const quietMark = h.mock.events.lens.length;
    h.driver.steps(120); // 2s: pulse + completion age out
    renderer.invalidate(); // explicitly sample the now-idle state
    h.driver.steps(1);
    const quietKinds = seriesSince(h, quietMark, 'uOpticKind');
    const quietFlows = seriesSince(h, quietMark, 'uFlow');
    expect(quietKinds.length).toBeGreaterThan(0);
    expect(quietFlows.length).toBeGreaterThan(0);
    expect(quietKinds.every(a => a[0] === 0)).toBe(true);
    expect(quietFlows.every(a => a[0] === -1)).toBe(true);
    expect(h.driver.pending).toBe(0); // back to idle
    renderer.destroy();
  });

  it('a freshly appended message-bubble pulses while a plain glass control stays quiet', async () => {
    const h = createHarness();
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    expect(h.driver.pending).toBe(0);

    const control = document.createElement('div');
    control.dataset.glass = 'free';
    h.stage.append(control);
    mockRect(control, 40, 200, 120, 70);
    const bubble = document.createElement('div');
    bubble.className = 'message-bubble';
    bubble.dataset.glass = 'free';
    h.stage.append(bubble);
    mockRect(bubble, 120, 200, 220, 70);
    await settle();
    h.driver.steps(40);

    const kinds = series(h, 'lens', 'uOpticKind');
    expect(kinds.length).toBeGreaterThan(0);
    expect(kinds.every(a => a[0] === 0)).toBe(true);
    const flows = series(h, 'lens', 'uFlow').map(a => a[0]);
    const controlFlows = flows.filter((_, index) => index % 2 === 0);
    const bubbleFlows = flows.filter((_, index) => index % 2 === 1);
    expect(controlFlows.every(value => value === -1)).toBe(true);
    expect(Math.max(...bubbleFlows)).toBeGreaterThan(0.3); // the sweep
    const halos = series(h, 'lens', 'uOptic').map(a => a[2]);
    const controlHalos = halos.filter((_, index) => index % 2 === 0);
    const bubbleHalos = halos.filter((_, index) => index % 2 === 1);
    expect(controlHalos.every(value => value === 0)).toBe(true);
    expect(Math.max(...bubbleHalos)).toBeGreaterThan(0.15); // emission halo rides the rim

    h.driver.steps(80); // pulse (700ms) ages out
    const after = series(h, 'lens', 'uFlow').map(a => a[0]);
    expect(after[after.length - 1]).toBe(-1);
    expect(h.driver.pending).toBe(0);
    renderer.destroy();
  });

  it('determinate data-lg-progress drives the fill level directly and keeps the pump alive', async () => {
    const h = createHarness();
    const bubble = glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);

    const mark = h.mock.events.lens.length;
    bubble.dataset.lgProgress = '0.42';
    await settle();
    h.driver.steps(30);
    const kinds = seriesSince(h, mark, 'uOpticKind');
    const fills = seriesSince(h, mark, 'uOptic');
    expect(kinds.length).toBeGreaterThan(0);
    expect(fills.length).toBeGreaterThan(0);
    expect(kinds.every(a => a[0] === 1)).toBe(true);
    expect(fills.every(a => Math.abs(a[0] - 0.42) < 1e-9)).toBe(true);
    h.driver.steps(120);
    expect(h.driver.pending).toBe(1); // still animating — determinate glass is live glass
    renderer.destroy();
  });

  it('reduced-motion: streaming renders a static fill, the clock stays frozen and the pump is not kept alive', async () => {
    const h = createHarness();
    const bubble = glassChild(h.stage);
    h.mqState.matches = true;
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    expect(h.driver.pending).toBe(0);

    const mark = h.mock.events.lens.length;
    bubble.dataset.messageStatus = 'streaming';
    await settle(); // invalidate(600) — frames run, but time never advances
    h.driver.steps(40);
    const kinds = seriesSince(h, mark, 'uOpticKind');
    const waves = seriesSince(h, mark, 'uWaveTime');
    const fills = seriesSince(h, mark, 'uOptic');
    expect(kinds.length).toBeGreaterThan(0);
    expect(waves.length).toBeGreaterThan(0);
    expect(fills.length).toBeGreaterThan(0);
    expect(kinds.every(a => a[0] === 1)).toBe(true);
    expect(waves.every(a => a[0] === 0)).toBe(true);
    expect(fills.every(a => Math.abs(a[0] - 0.5) < 1e-9)).toBe(true);
    h.driver.steps(50);
    expect(h.driver.pending).toBe(0); // no idle burn under reduced motion
    renderer.destroy();
  });
});

/* ================================================================== *
 * 6. Renderer regression gates: matrix inverse, GPU lifecycle, resize,
 *    material routing, semantic precedence and dirty-rect compositing.
 * ================================================================== */
describe('GlassRenderer regression gates', () => {
  it('inverts a non-symmetric ancestor/child transform to the identity', () => {
    const h = createHarness();
    const wrapper = document.createElement('div');
    const el = glassChild(h.stage);
    wrapper.append(el);
    h.stage.append(wrapper);
    wrapper.style.transform = 'matrix(1.1,0.2,-0.1,0.9,0,0)';
    el.style.transform = 'matrix(1.2,0.3,-0.2,0.8,0,0)';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);

    const inverse = series(h, 'lens', 'uInverse')[0];
    expect(inverse).toHaveLength(4);
    const [a, b, c, d] = inverse;
    // uInverse is column-major. CSS matrices are top-down while shader space is
    // bottom-up, so it inverts S * original * S where S=diag(1,-1).
    const original = { a: 1.1 * 1.2 + -0.1 * 0.3, b: 0.2 * 1.2 + 0.9 * 0.3, c: 1.1 * -0.2 + -0.1 * 0.8, d: 0.2 * -0.2 + 0.9 * 0.8 };
    expect(a * original.a - c * original.b).toBeCloseTo(1, 10);
    expect(-a * original.c + c * original.d).toBeCloseTo(0, 10);
    expect(b * original.a - d * original.b).toBeCloseTo(0, 10);
    expect(-b * original.c + d * original.d).toBeCloseTo(1, 10);
    renderer.destroy();
  });

  it('maps a CSS shear back into bottom-up shader coordinates', () => {
    const h = createHarness();
    const wrapper = document.createElement('div');
    const el = glassChild(h.stage);
    wrapper.append(el);
    h.stage.append(wrapper);
    wrapper.style.transform = 'matrix(1,0,0.5,1,0,0)';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);

    const inverse = series(h, 'lens', 'uInverse')[0];
    expect(inverse).toEqual([1, 0, 0.5, 1]);
    // world_gl=(10,-20) is CSS local=(0,-20) after the Y-axis flip.
    const [a, b, c, d] = inverse;
    expect([a * 10 + c * -20, b * 10 + d * -20]).toEqual([0, -20]);
    renderer.destroy();
  });

  it('completes an immediate suspend→resume while loseContext is still queued', async () => {
    const h = createHarness();
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);
    expect(renderer.suspended).toBe(false);

    renderer.suspendGPU();
    expect(h.mock.isContextLost()).toBe(true);
    renderer.resumeGPU(); // before webglcontextlost is delivered
    expect(h.canvas.dataset.nekoLgState).toBe('restoring');
    expect(h.mock.restoreContext).not.toHaveBeenCalled();

    h.mock.dispatchContextLost(h.canvas);
    expect(h.mock.restoreContext).not.toHaveBeenCalled();
    await Promise.resolve();
    expect(h.mock.restoreContext).toHaveBeenCalledTimes(1);
    h.mock.dispatchContextRestored(h.canvas);
    h.driver.steps(1);
    expect(renderer.suspended).toBe(false);
    expect(renderer.lost).toBe(false);
    expect(h.canvas.hidden).toBe(false);
    expect(h.canvas.dataset.nekoLgState).toBe('active');
  });

  it('disposes artwork-owned listeners when the renderer is destroyed', () => {
    const h = createHarness();
    const dispose = vi.fn();
    const artwork = Object.assign(() => {}, { dispose });
    const renderer = createRenderer(h.canvas, h.stage, { artwork });
    renderer.destroy();
    expect(dispose).toHaveBeenCalledTimes(1);
  });

  it('releases every live GL resource across suspend/resume without WEBGL_lose_context', () => {
    const h = createHarness({ loseContextExtension: false });
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);
    for (let i = 0; i < 3; i++) {
      renderer.suspendGPU();
      expect(h.mock.isContextLost()).toBe(false);
      renderer.resumeGPU();
      h.driver.steps(1);
    }

    expect(h.mock.contextOptions).toHaveLength(1); // the live context is reused
    expect(h.mock.resourceAllocations).toEqual({
      programs: 12, buffers: 4, vertexArrays: 4, textures: 12, framebuffers: 8,
    });
    expect(h.mock.resourceDeletions).toEqual({
      programs: 9, buffers: 3, vertexArrays: 3, textures: 9, framebuffers: 6,
    });
    renderer.destroy();
    expect(h.mock.resourceDeletions).toEqual(h.mock.resourceAllocations);
  });

  it('deletes the program and both shaders when shader compilation fails', () => {
    const h = createHarness({ loseContextExtension: false });
    const gl = h.mock.gl;
    const getShaderParameter = gl.getShaderParameter.bind(gl);
    let compileChecks = 0;
    vi.spyOn(gl, 'getShaderParameter').mockImplementation((s, pname) => {
      if (pname === gl.COMPILE_STATUS) return ++compileChecks === 1; // vertex succeeds, fragment fails
      return getShaderParameter(s, pname);
    });
    const createShader = vi.spyOn(gl, 'createShader');
    const createProgram = vi.spyOn(gl, 'createProgram');
    const deleteShader = vi.spyOn(gl, 'deleteShader');
    const deleteProgram = vi.spyOn(gl, 'deleteProgram');
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });

    renderer.startGPU();

    expect(renderer.suspended).toBe(true);
    expect(h.stage.classList.contains('neko-lg-fallback')).toBe(true);
    expect(createProgram).toHaveBeenCalledTimes(1);
    expect(deleteProgram).toHaveBeenCalledTimes(1);
    expect(deleteProgram).toHaveBeenCalledWith(createProgram.mock.results[0].value);
    expect(createShader).toHaveBeenCalledTimes(2);
    expect(deleteShader).toHaveBeenCalledTimes(2);
    for (const result of createShader.mock.results) {
      expect(deleteShader).toHaveBeenCalledWith(result.value);
    }
    expect(h.mock.resourceAllocations.programs).toBe(1);
    expect(h.mock.resourceDeletions.programs).toBe(1);
  });

  it('deletes the program and both shaders when program linking fails', () => {
    const h = createHarness({ loseContextExtension: false });
    const gl = h.mock.gl;
    const getProgramParameter = gl.getProgramParameter.bind(gl);
    vi.spyOn(gl, 'getProgramParameter').mockImplementation((p, pname) =>
      pname === gl.LINK_STATUS ? false : getProgramParameter(p, pname));
    const createShader = vi.spyOn(gl, 'createShader');
    const createProgram = vi.spyOn(gl, 'createProgram');
    const deleteShader = vi.spyOn(gl, 'deleteShader');
    const deleteProgram = vi.spyOn(gl, 'deleteProgram');
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });

    renderer.startGPU();

    expect(renderer.suspended).toBe(true);
    expect(h.stage.classList.contains('neko-lg-fallback')).toBe(true);
    expect(createProgram).toHaveBeenCalledTimes(1);
    expect(deleteProgram).toHaveBeenCalledTimes(1);
    expect(deleteProgram).toHaveBeenCalledWith(createProgram.mock.results[0].value);
    expect(createShader).toHaveBeenCalledTimes(2);
    expect(deleteShader).toHaveBeenCalledTimes(2);
    for (const result of createShader.mock.results) {
      expect(deleteShader).toHaveBeenCalledWith(result.value);
    }
    expect(h.mock.resourceAllocations.programs).toBe(1);
    expect(h.mock.resourceDeletions.programs).toBe(1);
  });

  it('rolls back already-linked programs when a later program allocation fails', () => {
    const h = createHarness({ loseContextExtension: false });
    const gl = h.mock.gl;
    const allocateProgram = gl.createProgram.bind(gl);
    let allocations = 0;
    const createProgram = vi.spyOn(gl, 'createProgram').mockImplementation(() =>
      // WebGL returns null on allocation failure; the mock's declared return
      // type is narrower, so cast only this intentional failure injection.
      (++allocations === 3 ? null : allocateProgram()) as WebGLProgram);
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });

    renderer.startGPU();

    expect(createProgram).toHaveBeenCalledTimes(3);
    expect(renderer.suspended).toBe(true);
    expect(h.stage.classList.contains('neko-lg-fallback')).toBe(true);
    expect(h.mock.resourceAllocations.programs).toBe(2);
    expect(h.mock.resourceDeletions.programs).toBe(2);
  });

  it('honors reduced-motion changes after construction without reloading', () => {
    const h = createHarness();
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);

    const mark = h.mock.events.background.length;
    h.mqState.setMatches(true);
    h.driver.steps(1);
    const reduced = h.mock.events.background.slice(mark);
    expect(reduced.length).toBeGreaterThan(0);
    expect(reduced.filter(e => e.name === 'uAnimate').every(e => e.args[0] === 0)).toBe(true);
    const frozen = reduced.filter(e => e.name === 'uTime').map(e => e.args[0]).pop() as number;
    h.driver.steps(5);
    expect(h.mock.events.background.slice(mark).filter(e => e.name === 'uTime').map(e => e.args[0]).every(v => v === frozen)).toBe(true);

    const resumedMark = h.mock.events.background.length;
    h.mqState.setMatches(false);
    h.driver.steps(2);
    const resumed = h.mock.events.background.slice(resumedMark);
    expect(resumed.filter(e => e.name === 'uAnimate').every(e => e.args[0] === 1)).toBe(true);
    expect(series(h, 'background', 'uTime').map(a => a[0]).pop()).toBeGreaterThan(frozen);
  });

  it('resizes the canvas and FBO textures on window resize and caps DPR for many lenses', () => {
    const h = createHarness();
    vi.stubGlobal('devicePixelRatio', 2);
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    expect(h.canvas.width).toBe(1400); // 800 * min(2, 1.75)
    expect(h.canvas.height).toBe(1050);

    mockRect(h.stage, 0, 0, 400, 300);
    window.dispatchEvent(new Event('resize'));
    expect(h.canvas.width).toBe(700);
    expect(h.canvas.height).toBe(525);

    for (let i = 0; i < 50; i++) {
      const el = document.createElement('div');
      el.dataset.glass = 'free';
      h.stage.append(el);
      mockRect(el, 10 + (i % 10) * 35, 10 + Math.floor(i / 10) * 45, 20, 20);
    }
    window.dispatchEvent(new Event('resize'));
    expect(renderer.dpr).toBe(1.25);
    expect(h.canvas.width).toBe(500);
    expect(h.canvas.height).toBe(375);
    expect(h.mock.textureAllocations).toContainEqual({ width: 500, height: 375 });
    expect(h.mock.contextOptions[0].preserveDrawingBuffer).toBe(false);
  });

  it('routes normalized theme material fields into lens shader uniforms', () => {
    const h = createHarness();
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, {
      artwork: () => {},
      settings: {
        refraction: 0.4, dispersion: 0.2, blur: 0.1, dark: true,
        tint: [0.1, 0.2, 0.3], highlight: [0.7, 0.8, 0.9],
        emission: [0.2, 0.3, 0.4],
      },
    });
    renderer.startGPU();
    h.driver.steps(1);
    expect(series(h, 'lens', 'uTintColor')[0]).toEqual([0.1, 0.2, 0.3]);
    expect(series(h, 'lens', 'uHighlightColor')[0]).toEqual([0.7, 0.8, 0.9]);
    expect(series(h, 'lens', 'uEmission')[0]).toEqual([0.2, 0.3, 0.4]);
  });

  it('uses the Lens dark tint when the theme does not provide an explicit tint', () => {
    const h = createHarness();
    glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, {
      artwork: () => {},
      settings: { dark: true, scene: 'theme' },
    });
    renderer.startGPU();
    h.driver.steps(1);
    expect(series(h, 'lens', 'uTintColor')[0]).toEqual([0.16, 0.24, 0.34]);
  });

  it('keeps same-depth lens order when only one jelly lens is refreshed', async () => {
    const h = createHarness();
    const first = glassChild(h.stage);
    const second = glassChild(h.stage);
    mockRect(second, 420, 80, 200, 60);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);
    expect(series(h, 'lens', 'uBox').map(args => args[0])).toEqual([100, 420]);

    first.dataset.nekoJelly = 'press';
    first.style.setProperty('--jelly-matrix', 'matrix(1.02,0,0,0.98,0,0)');
    await flushMutations();
    const mark = h.mock.events.lens.length;
    h.driver.steps(1);
    const boxes = h.mock.events.lens.slice(mark).filter(event => event.name === 'uBox').map(event => event.args[0]);
    expect(boxes).toEqual([100, 420]);
  });

  it('does not let a pending jelly target downgrade a full geometry refresh', async () => {
    const h = createHarness();
    const moving = glassChild(h.stage);
    const stationary = glassChild(h.stage);
    mockRect(stationary, 420, 80, 200, 60);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);

    mockRect(stationary, 440, 90, 200, 60);
    renderer.invalidate();
    moving.dataset.nekoJelly = 'press';
    moving.style.setProperty('--jelly-matrix', 'matrix(1.02,0,0,0.98,0,0)');
    await flushMutations();
    const mark = h.mock.events.lens.length;
    h.driver.steps(1);
    const boxes = h.mock.events.lens.slice(mark).filter(event => event.name === 'uBox').map(event => event.args[0]);
    expect(boxes).toEqual([100, 440]);
  });

  it('resolves percentage border radii against both box dimensions', () => {
    const h = createHarness();
    const el = glassChild(h.stage); // 200×60
    el.style.borderTopLeftRadius = '50%';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);
    expect(series(h, 'lens', 'uRadius')[0][0]).toBe(30); // min(100, 30)
  });

  it('explicit data-lg-progress wins over completion and pulse transients', async () => {
    const h = createHarness();
    const bubble = glassChild(h.stage);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    bubble.dataset.messageStatus = 'streaming';
    await flushMutations();
    h.driver.steps(1);

    const mark = h.mock.events.lens.length;
    bubble.dataset.lgProgress = '0.42';
    bubble.dataset.messageStatus = 'sent';
    await flushMutations();
    h.driver.steps(20);
    const fills = h.mock.events.lens.slice(mark).filter(e => e.name === 'uOptic').map(e => e.args[0]);
    expect(fills.length).toBeGreaterThan(0);
    expect(fills.every(v => Math.abs(v - 0.42) < 1e-9)).toBe(true);
  });

  it('clears a stale completion when the same bubble starts streaming again', async () => {
    const h = createHarness();
    const bubble = glassChild(h.stage);
    bubble.className = 'message-bubble';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    bubble.dataset.messageStatus = 'streaming';
    await flushMutations();
    h.driver.steps(1);
    bubble.dataset.messageStatus = 'sent';
    await flushMutations();
    const completions = Reflect.get(renderer, 'completions') as WeakMap<Element, number>;
    expect(completions.has(bubble)).toBe(true);

    bubble.dataset.messageStatus = 'streaming';
    await flushMutations();
    expect(completions.has(bubble)).toBe(false);
  });

  it('does not overwrite an observer-recorded completion time with the wasStreaming fallback', async () => {
    const h = createHarness();
    const bubble = glassChild(h.stage);
    bubble.className = 'message-bubble';
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    bubble.dataset.messageStatus = 'streaming';
    await flushMutations();
    h.driver.steps(1);

    bubble.dataset.messageStatus = 'sent';
    await flushMutations();
    const completions = Reflect.get(renderer, 'completions') as WeakMap<Element, number>;
    const observedAt = completions.get(bubble);
    expect(observedAt).toBeTypeOf('number');
    h.driver.step(120);
    expect(completions.get(bubble)).toBe(observedAt);
    renderer.destroy();
  });

  it('reduced-motion skips fresh-bubble pulses and completion transients', async () => {
    const h = createHarness();
    h.mqState.matches = true;
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);

    const bubble = document.createElement('div');
    bubble.className = 'message-bubble';
    bubble.dataset.glass = 'free';
    h.stage.append(bubble);
    mockRect(bubble, 100, 80, 200, 60);
    await flushMutations();
    h.driver.steps(1);
    expect(series(h, 'lens', 'uOpticKind').pop()?.[0]).toBe(0);
    expect(series(h, 'lens', 'uFlow').pop()?.[0]).toBe(-1);

    bubble.dataset.messageStatus = 'streaming';
    await flushMutations();
    h.driver.steps(1);
    bubble.dataset.messageStatus = 'sent';
    await flushMutations();
    h.driver.steps(1);
    expect(series(h, 'lens', 'uOpticKind').pop()?.[0]).toBe(0);
    expect(series(h, 'lens', 'uOptic').pop()?.[0]).toBe(0);
    expect(series(h, 'lens', 'uFlow').pop()?.[0]).toBe(-1);
  });

  it('jelly transform mutations reread only the moving lens, not the whole stage', async () => {
    const h = createHarness();
    const moving = glassChild(h.stage);
    const stationary = glassChild(h.stage);
    mockRect(stationary, 400, 80, 200, 60);
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    renderer.setScene('theme');
    h.driver.steps(12);
    await flushMutations(); // deliver startup class mutations before registering jelly
    const jelly = new JellyPressController(renderer, { intensity: 0.7 });
    renderer.setMotionSource(jelly);
    jelly.register(moving);
    cleanups.push(() => jelly.destroy());
    h.driver.steps(1);
    await flushMutations();
    // Drain the geometry refresh queued by register()/its style mutation
    // before measuring the gesture itself.
    h.driver.steps(2);
    await flushMutations();

    const movingRect = vi.mocked(moving.getBoundingClientRect);
    const stationaryRect = vi.mocked(stationary.getBoundingClientRect);
    movingRect.mockClear();
    stationaryRect.mockClear();
    moving.dispatchEvent(pointerEvent('pointerdown', 100, 100) as Event);
    window.dispatchEvent(pointerEvent('pointermove', 145, 100) as Event);
    h.driver.steps(5);
    await flushMutations();
    h.driver.step();
    expect(movingRect).toHaveBeenCalled();
    expect(stationaryRect).not.toHaveBeenCalled();
  });

  it('50 lenses blit only their padded dirty rectangles, not 50 full canvases', () => {
    const h = createHarness();
    for (let i = 0; i < 50; i++) {
      const el = document.createElement('div');
      el.dataset.glass = 'free';
      h.stage.append(el);
      mockRect(el, 10 + (i % 10) * 70, 10 + Math.floor(i / 10) * 80, 40, 20);
    }
    const renderer = createRenderer(h.canvas, h.stage, { artwork: () => {} });
    renderer.startGPU();
    h.driver.steps(1);

    expect(renderer.stats.lenses).toBe(50);
    expect(renderer.stats.blits).toBe(50);
    const lensBlits = h.mock.blits.slice(0, renderer.stats.blits);
    const copiedPixels = lensBlits.reduce((sum, b) => sum + (b.src[2] - b.src[0]) * (b.src[3] - b.src[1]), 0);
    expect(copiedPixels).toBe(renderer.stats.blitPixels);
    expect(copiedPixels).toBeLessThan(50 * 800 * 600 / 10);
    expect(lensBlits.every(b => b.src[2] - b.src[0] <= 112 && b.src[3] - b.src[1] <= 92)).toBe(true);
    expect(renderer.stats.unionPixels).toBeLessThan(800 * 600);
  });
});
