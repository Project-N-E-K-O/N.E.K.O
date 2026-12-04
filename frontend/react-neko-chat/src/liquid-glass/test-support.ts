/**
 * Shared test harness for the liquid-glass suites — jsdom has no WebGL,
 * matchMedia, IntersectionObserver or DOMMatrix, so the renderer/jelly tests
 * drive them against a recording mock GL context with a manual rAF clock.
 *
 * Lives in a non-test module (imported only by *.test.ts files) so importing
 * the harness never double-registers another suite's tests.
 */
import { vi } from 'vitest';
import type { GlassRenderer } from './renderer';

export interface UniformEvent {
  frame: number;
  name: string;
  args: number[];
}

export interface BlitEvent {
  frame: number;
  src: [number, number, number, number];
  dst: [number, number, number, number];
}

export interface MockGL {
  gl: WebGL2RenderingContext;
  events: Record<string, UniformEvent[]>;
  lensDraws: () => number;
  backgroundDraws: () => number;
  copyDraws: () => number;
  blits: BlitEvent[];
  scissorCalls: [number, number, number, number][];
  textureAllocations: { width: number; height: number }[];
  resourceAllocations: ResourceCounts;
  resourceDeletions: ResourceCounts;
  contextOptions: WebGLContextAttributes[];
  isContextLost: () => boolean;
  loseContext: ReturnType<typeof vi.fn>;
  restoreContext: ReturnType<typeof vi.fn>;
  dispatchContextLost: (canvas: HTMLCanvasElement) => void;
  dispatchContextRestored: (canvas: HTMLCanvasElement) => void;
}

const mockFactories = new WeakMap<MockGL, () => MockGL>();

export interface ResourceCounts {
  programs: number;
  buffers: number;
  vertexArrays: number;
  textures: number;
  framebuffers: number;
}

/** Uniforms the renderer looks up per program (keys of p.uniforms.*). */
const UNIFORM_NAMES: Record<string, string[]> = {
  background: ['uArtwork', 'uTime', 'uAnimate', 'uGrid', 'uBrightness', 'uResolution', 'uQuad'],
  copy: ['uScene', 'uResolution', 'uQuad', 'uOpacity'],
  lens: [
    'uScene', 'uResolution', 'uQuad', 'uBox', 'uRadius', 'uScale', 'uLocalSize', 'uInverse',
    'uBend', 'uPressure', 'uEnergy', 'uPointer', 'uRefraction', 'uBlur', 'uDispersion',
    'uTint', 'uDark', 'uAccent', 'uOpacity', 'uOpticKind', 'uOptic', 'uEmission', 'uFlow',
    'uTintColor', 'uHighlightColor',
    'uZoom', 'uWaveTime', 'uCompare', 'uHover',
  ],
};

export function createMockGL(
  frameClock: { frameIndex: number },
  { loseContextExtension = true }: { loseContextExtension?: boolean } = {},
): MockGL {
  const events: Record<string, UniformEvent[]> = { background: [], copy: [], lens: [] };
  const blits: BlitEvent[] = [];
  const scissorCalls: [number, number, number, number][] = [];
  const textureAllocations: { width: number; height: number }[] = [];
  const resourceAllocations: ResourceCounts = {
    programs: 0, buffers: 0, vertexArrays: 0, textures: 0, framebuffers: 0,
  };
  const resourceDeletions: ResourceCounts = {
    programs: 0, buffers: 0, vertexArrays: 0, textures: 0, framebuffers: 0,
  };
  const contextOptions: WebGLContextAttributes[] = [];
  let lensDrawCount = 0;
  let backgroundDrawCount = 0;
  let copyDrawCount = 0;
  let currentKind = '';
  let contextLost = false;
  let dispatchingLoss = false;
  let lossPrevented = false;
  let restoreRequested = false;
  const loseContext = vi.fn(() => { contextLost = true; });
  const restoreContext = vi.fn(() => {
    // The browser rejects restoration while it is still dispatching the loss
    // event. Keep "requested" separate from the eventual restored event.
    if (dispatchingLoss || !contextLost || !lossPrevented) return false;
    restoreRequested = true;
    return true;
  });
  const contextExtension = { loseContext, restoreContext };
  const record = (name: string | WebGLUniformLocation | null, ...args: number[]) => {
    if (typeof name !== 'string') return;
    events[currentKind].push({ frame: frameClock.frameIndex, name, args });
  };
  const detectKind = (p: Record<string, any>) => {
    for (const s of p.__shaders as { __src: string }[]) {
      if (s.__src.includes('uAnimate')) return 'background';
      if (s.__src.includes('uBend')) return 'lens';
    }
    return 'copy';
  };
  const gl: Record<string, any> = {
    // constants
    VERTEX_SHADER: 1, FRAGMENT_SHADER: 2, COMPILE_STATUS: 1, LINK_STATUS: 2, ACTIVE_UNIFORMS: 3,
    ARRAY_BUFFER: 1, STATIC_DRAW: 1, TEXTURE_2D: 1, TEXTURE_MIN_FILTER: 1, TEXTURE_MAG_FILTER: 1,
    TEXTURE_WRAP_S: 1, TEXTURE_WRAP_T: 1, LINEAR: 1, CLAMP_TO_EDGE: 1, RGBA: 1, UNSIGNED_BYTE: 1,
    FRAMEBUFFER: 36006, COLOR_ATTACHMENT0: 36064, FRAMEBUFFER_COMPLETE: 36053, DEPTH_TEST: 1,
    BLEND: 1, TRIANGLES: 1, READ_FRAMEBUFFER: 36008, DRAW_FRAMEBUFFER: 36009, SCISSOR_TEST: 1,
    COLOR_BUFFER_BIT: 1, NEAREST: 1, FLOAT: 1, UNPACK_FLIP_Y_WEBGL: 1,
    // shader plumbing
    createShader: (type: number) => ({ __type: type, __src: '' }),
    shaderSource: (s: any, src: string) => { s.__src = src; },
    compileShader: () => {},
    getShaderParameter: () => true,
    getShaderInfoLog: () => '',
    deleteShader: () => {},
    createProgram: () => {
      resourceAllocations.programs++;
      return { __shaders: [], __kind: '' };
    },
    attachShader: (p: any, s: any) => { p.__shaders.push(s); },
    linkProgram: (p: any) => { p.__kind = detectKind(p); },
    getProgramParameter: (p: any, pname: number) =>
      pname === 3 ? UNIFORM_NAMES[p.__kind].length : true,
    getProgramInfoLog: () => '',
    getActiveUniform: (p: any, i: number) => ({ name: UNIFORM_NAMES[p.__kind][i] }),
    getUniformLocation: (_p: any, name: string) => name,
    deleteProgram: () => { resourceDeletions.programs++; },
    useProgram: (p: any) => { currentKind = p.__kind; },
    // buffers / VAO
    createBuffer: () => {
      resourceAllocations.buffers++;
      return {};
    },
    bindBuffer: () => {}, bufferData: () => {},
    createVertexArray: () => {
      resourceAllocations.vertexArrays++;
      return {};
    }, bindVertexArray: () => {},
    deleteBuffer: () => { resourceDeletions.buffers++; },
    deleteVertexArray: () => { resourceDeletions.vertexArrays++; },
    // textures
    createTexture: () => {
      resourceAllocations.textures++;
      return {};
    }, bindTexture: () => {}, texParameteri: () => {},
    texImage2D: (_target: number, _level: number, _internal: number, ...args: unknown[]) => {
      if (args.length === 6) textureAllocations.push({ width: args[0] as number, height: args[1] as number });
    }, pixelStorei: () => {}, deleteTexture: () => { resourceDeletions.textures++; },
    // framebuffers
    createFramebuffer: () => {
      resourceAllocations.framebuffers++;
      return {};
    }, bindFramebuffer: () => {}, framebufferTexture2D: () => {},
    checkFramebufferStatus: () => 36053,
    blitFramebuffer: (
      sx: number, sy: number, sr: number, st: number,
      dx: number, dy: number, dr: number, dt: number,
    ) => { blits.push({ frame: frameClock.frameIndex, src: [sx, sy, sr, st], dst: [dx, dy, dr, dt] }); },
    deleteFramebuffer: () => { resourceDeletions.framebuffers++; },
    // state
    disable: () => {}, enable: () => {}, scissor: (x: number, y: number, w: number, h: number) => { scissorCalls.push([x, y, w, h]); },
    viewport: () => {}, activeTexture: () => {},
    getAttribLocation: () => 0, enableVertexAttribArray: () => {}, vertexAttribPointer: () => {},
    drawArrays: () => {
      if (currentKind === 'lens') lensDrawCount += 1;
      if (currentKind === 'background') backgroundDrawCount += 1;
      if (currentKind === 'copy') copyDrawCount += 1;
    },
    getExtension: (name: string) =>
      loseContextExtension && name === 'WEBGL_lose_context' ? contextExtension : null,
    isContextLost: () => contextLost,
    // uniform setters (recorded)
    uniform1i: (l: any, x: number) => record(l, x),
    uniform1f: (l: any, x: number) => record(l, x),
    uniform2f: (l: any, x: number, y: number) => record(l, x, y),
    uniform4f: (l: any, x: number, y: number, z: number, w: number) => record(l, x, y, z, w),
    uniform4fv: (l: any, v: Float32List) => record(l, ...Array.from(v as number[])),
    uniform3fv: (l: any, v: Float32List) => record(l, ...Array.from(v as number[])),
    uniformMatrix2fv: (l: any, _t: boolean, v: Float32List) => record(l, ...Array.from(v as number[])),
  };
  const mock: MockGL = {
    gl: gl as unknown as WebGL2RenderingContext,
    events,
    lensDraws: () => lensDrawCount,
    backgroundDraws: () => backgroundDrawCount,
    copyDraws: () => copyDrawCount,
    blits,
    scissorCalls,
    textureAllocations,
    resourceAllocations,
    resourceDeletions,
    contextOptions,
    isContextLost: () => contextLost,
    loseContext,
    restoreContext,
    dispatchContextLost: canvas => {
      contextLost = true;
      dispatchingLoss = true;
      try {
        const event = new Event('webglcontextlost', { cancelable: true });
        canvas.dispatchEvent(event);
        lossPrevented = event.defaultPrevented;
      } finally {
        dispatchingLoss = false;
      }
    },
    dispatchContextRestored: canvas => {
      if (!restoreRequested) return;
      contextLost = false;
      restoreRequested = false;
      canvas.dispatchEvent(new Event('webglcontextrestored'));
    },
  };
  mockFactories.set(mock, () => createMockGL(frameClock, { loseContextExtension }));
  return mock;
}

/** Minimal 2×3 matrix — jsdom has no DOMMatrix; computed transforms are 'none'
 *  here so identity semantics are all readGeometry() ever exercises. */
class DOMMatrixStub {
  a = 1; b = 0; c = 0; d = 1; e = 0; f = 0;
  constructor(init?: string | { a: number; b: number; c: number; d: number; e: number; f: number }) {
    if (typeof init === 'string') {
      const values = init.match(/^matrix\(([^)]+)\)$/)?.[1].split(',').map(Number);
      if (values?.length === 6) {
        [this.a, this.b, this.c, this.d, this.e, this.f] = values;
      }
    } else if (init) {
      this.a = init.a; this.b = init.b; this.c = init.c; this.d = init.d; this.e = init.e; this.f = init.f;
    }
  }
  multiply(o: DOMMatrixStub): DOMMatrixStub {
    const r = new DOMMatrixStub();
    r.a = this.a * o.a + this.c * o.b;
    r.b = this.b * o.a + this.d * o.b;
    r.c = this.a * o.c + this.c * o.d;
    r.d = this.b * o.c + this.d * o.d;
    r.e = this.a * o.e + this.c * o.f + this.e;
    r.f = this.b * o.e + this.d * o.f + this.f;
    return r;
  }
}

export interface MediaState {
  matches: boolean;
  setMatches: (matches: boolean) => void;
}

export function installEnvironment({ autoActivateIO = false } = {}): { driver: RafDriver; mqState: MediaState } {
  const driver = new RafDriver();
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const mqState: MediaState = {
    matches: false,
    setMatches: matches => {
      mqState.matches = matches;
      for (const listener of listeners) listener({ matches } as MediaQueryListEvent);
    },
  };
  const mediaQuery = {
    get matches() { return mqState.matches; },
    addEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => listeners.delete(listener),
  };
  vi.stubGlobal('requestAnimationFrame', driver.raf);
  vi.stubGlobal('cancelAnimationFrame', driver.cancel);
  vi.stubGlobal('matchMedia', () => mediaQuery);
  vi.spyOn(performance, 'now').mockImplementation(() => driver.time);
  class IOStub {
    constructor(private cb: (entries: { isIntersecting: boolean }[]) => void) {}
    observe() {
      if (autoActivateIO) queueMicrotask(() => this.cb([{ isIntersecting: true }]));
    }
    unobserve() {} disconnect() {} takeRecords() { return []; }
  }
  vi.stubGlobal('IntersectionObserver', IOStub);
  if (typeof globalThis.DOMMatrix === 'undefined') vi.stubGlobal('DOMMatrix', DOMMatrixStub);
  return { driver, mqState };
}

export function stubWebGL(mock: MockGL): WeakMap<HTMLCanvasElement, MockGL> {
  const contexts = new WeakMap<HTMLCanvasElement, MockGL>();
  const create = mockFactories.get(mock) ?? (() => mock);
  let first = true;
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (
    this: HTMLCanvasElement, type: string,
  ) {
    if (type !== 'webgl2') return null;
    let context = contexts.get(this);
    if (!context) {
      // Capability probes lose their throwaway context. Keep that state away
      // from the production canvas, which is normally the next one requested.
      context = first ? mock : create();
      first = false;
      contexts.set(this, context);
    }
    context.contextOptions.push(arguments[1] as WebGLContextAttributes);
    return context.gl;
  });
  return contexts;
}

export function mockRect(el: HTMLElement, x: number, y: number, w: number, h: number): void {
  const rect = { x, y, width: w, height: h, left: x, top: y, right: x + w, bottom: y + h, toJSON: () => rect };
  vi.spyOn(el, 'getBoundingClientRect').mockReturnValue(rect as DOMRect);
  vi.spyOn(el, 'getClientRects').mockReturnValue([rect] as unknown as DOMRectList);
  Object.defineProperty(el, 'offsetWidth', { configurable: true, get: () => w });
  Object.defineProperty(el, 'offsetHeight', { configurable: true, get: () => h });
}

export function pointerEvent(type: string, x: number, y: number): Event {
  const ev = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0 });
  Object.defineProperty(ev, 'pointerId', { value: 1 });
  Object.defineProperty(ev, 'isPrimary', { value: true });
  Object.defineProperty(ev, 'buttons', { value: type === 'pointerup' || type === 'pointercancel' ? 0 : 1 });
  return ev;
}

const FRAME_MS = 1000 / 60;

export class RafDriver {
  private next = 1;
  private map = new Map<number, FrameRequestCallback>();
  time = 0;
  frameIndex = -1; // increments once per step, before callbacks run
  raf = (cb: FrameRequestCallback): number => {
    const id = this.next++;
    this.map.set(id, cb);
    return id;
  };
  cancel = (id: number): void => {
    this.map.delete(id);
  };
  get pending(): number {
    return this.map.size;
  }
  step(dtMs = FRAME_MS): void {
    this.time += dtMs;
    this.frameIndex += 1;
    const entries = [...this.map.entries()].sort((a, b) => a[0] - b[0]);
    for (const [id, cb] of entries) {
      if (this.map.get(id) !== cb) continue;
      this.map.delete(id);
      cb(this.time);
    }
  }
  steps(n: number, dtMs = FRAME_MS): void {
    for (let i = 0; i < n; i++) this.step(dtMs);
  }
}

/** Renderer-shaped stand-in for jelly tests (only invalidate is exercised). */
export function mockRenderer(): GlassRenderer {
  return { invalidate: vi.fn() } as unknown as GlassRenderer;
}
