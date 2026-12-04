import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, renderHook } from '@testing-library/react';
import { GlassRenderer } from './renderer';
import { createMockGL, installEnvironment, mockRect, stubWebGL } from './test-support';
import {
  glassThemeActive,
  LIQUID_GLASS_CHANNEL,
  LIQUID_GLASS_STORAGE_KEY,
  readLiquidGlassEnabled,
  resetLiquidGlassSupportCacheForTests,
  useLiquidGlass,
} from './useLiquidGlass';

describe('readLiquidGlassEnabled', () => {
  beforeEach(() => {
    window.localStorage.removeItem(LIQUID_GLASS_STORAGE_KEY);
  });

  it('defaults to enabled', () => {
    expect(readLiquidGlassEnabled()).toBe(true);
  });

  it('honors the explicit opt-out written by the settings switch', () => {
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    expect(readLiquidGlassEnabled()).toBe(false);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '1');
    expect(readLiquidGlassEnabled()).toBe(true);
  });

  it('treats a corrupted value as enabled', () => {
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, 'garbage');
    expect(readLiquidGlassEnabled()).toBe(true);
  });
});

describe('liquid glass channel contract', () => {
  it('uses the channel name the settings page posts to', () => {
    expect(LIQUID_GLASS_CHANNEL).toBe('neko:liquid-glass');
    expect(LIQUID_GLASS_STORAGE_KEY).toBe('neko.liquidGlass.webgl');
  });
});

class MockChannel {
  private listeners = new Map<string, Set<(event: { data: unknown }) => void>>();
  close = vi.fn();
  addEventListener(type: string, listener: (event: { data: unknown }) => void) {
    const listeners = this.listeners.get(type) ?? new Set();
    listeners.add(listener);
    this.listeners.set(type, listeners);
  }
  removeEventListener(type: string, listener: (event: { data: unknown }) => void) {
    this.listeners.get(type)?.delete(listener);
  }
  emit(data: unknown) {
    for (const listener of this.listeners.get('message') ?? []) listener({ data });
  }
}

class MockEventSource {
  private listeners = new Map<string, Set<(event: { data: string }) => void>>();
  close = vi.fn();
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: (event: { data: string }) => void) {
    const listeners = this.listeners.get(type) ?? new Set();
    listeners.add(listener);
    this.listeners.set(type, listeners);
  }
  emit(type: string, data: string) {
    for (const listener of this.listeners.get(type) ?? []) listener({ data });
  }
}

describe('glassThemeActive', () => {
  afterEach(() => {
    document.documentElement.style.removeProperty('--nts-glass-lens');
    document.documentElement.style.removeProperty('--nts-theme-effects');
  });

  it('is false without a glass theme package (the stock look is untouched)', () => {
    document.documentElement.style.setProperty('--nts-theme-effects', '1');
    expect(glassThemeActive()).toBe(false);
  });

  it('is false while the effects toggle is off, even with a glass theme', () => {
    document.documentElement.style.setProperty('--nts-glass-lens', '0.5');
    document.documentElement.style.setProperty('--nts-theme-effects', '0');
    expect(glassThemeActive()).toBe(false);
  });

  it('is true with a glass theme and the effects toggle on', () => {
    document.documentElement.style.setProperty('--nts-glass-lens', '0.5');
    document.documentElement.style.setProperty('--nts-theme-effects', '1');
    expect(glassThemeActive()).toBe(true);
  });
});

/* ------------------------------------------------------------------ *
 * Mount gating: the GPU tier (and the jelly gestures) must only
 * engage while a glass theme is active, the user has not opted out,
 * and the surface is the full chat window.
 * ------------------------------------------------------------------ */
describe('useLiquidGlass mount gating', () => {
  const cleanups: Array<() => void> = [];
  const channels: MockChannel[] = [];
  const sources: MockEventSource[] = [];
  let fetchMock: ReturnType<typeof vi.fn>;
  const tick = () => new Promise(resolve => setTimeout(resolve, 0));

  beforeEach(() => {
    resetLiquidGlassSupportCacheForTests();
    Object.defineProperty(window, 'electronShell', {
      configurable: true,
      value: { openExternal: () => undefined },
    });
    channels.length = 0;
    sources.length = 0;
    fetchMock = vi.fn(async () => ({
      ok: true, json: async () => ({ webgl_enabled: true, webgl_configured: true }),
    }));
    vi.stubGlobal('fetch', fetchMock);
    vi.stubGlobal('BroadcastChannel', class extends MockChannel {
      constructor() { super(); channels.push(this); }
    });
    vi.stubGlobal('EventSource', class extends MockEventSource {
      constructor(url: string) { super(url); sources.push(this); }
    });
  });

  afterEach(() => {
    cleanup();
    for (const fn of cleanups.splice(0)) { try { fn(); } catch { /* ignore */ } }
    vi.restoreAllMocks();
    document.documentElement.style.removeProperty('--nts-glass-lens');
    document.documentElement.removeAttribute('data-theme');
    window.localStorage.removeItem(LIQUID_GLASS_STORAGE_KEY);
    delete (window as unknown as { electronShell?: unknown }).electronShell;
    vi.unstubAllGlobals();
  });

  function setup({ webgl = true } = {}) {
    // autoActivateIO: the renderer's IntersectionObserver lease fires on
    // observe() like a real one would, so startGPU runs without a manual call.
    const env = installEnvironment({ autoActivateIO: true });
    const contexts = webgl ? stubWebGL(createMockGL(env.driver)) : undefined;
    if (!webgl) vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    const stage = document.createElement('div');
    const bubble = document.createElement('div');
    bubble.className = 'message-bubble';
    stage.append(bubble);
    document.body.append(stage);
    mockRect(stage, 0, 0, 800, 600);
    mockRect(bubble, 100, 100, 200, 60);
    cleanups.push(() => stage.remove());
    return { env, stage, bubble, contexts };
  }

  const setGlassTheme = (on: boolean) => {
    // Emulates the theme package stylesheet: lens knob + backend effects marker.
    if (on) {
      document.documentElement.style.setProperty('--nts-glass-lens', '0.5');
      document.documentElement.style.setProperty('--nts-theme-effects', '1');
    } else {
      document.documentElement.style.removeProperty('--nts-glass-lens');
      document.documentElement.style.removeProperty('--nts-theme-effects');
    }
  };

  it('never mounts without a glass theme — the stock look stays CSS', () => {
    const { stage, bubble } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, true));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    expect(bubble.dataset.glass).toBeUndefined(); // tagging only happens on mount
    expect(bubble.dataset.nekoJelly).toBeUndefined();
  });

  it('retries negative capability probes instead of caching failure', () => {
    setGlassTheme(true);
    const { stage } = setup();
    const probe = vi.mocked(HTMLCanvasElement.prototype.getContext);
    probe.mockReturnValue(null);
    const first = renderHook(() => useLiquidGlass({ current: stage }, true));
    first.unmount();
    const second = renderHook(() => useLiquidGlass({ current: stage }, true));
    expect(probe).toHaveBeenCalledTimes(2);
    second.unmount();
  });

  it('releases a probe context when another capability is missing', () => {
    setGlassTheme(true);
    const { stage } = setup();
    const loseContext = vi.fn();
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({
      getExtension: vi.fn(() => ({ loseContext })),
    } as unknown as WebGL2RenderingContext);
    vi.stubGlobal('ResizeObserver', undefined);
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    expect(loseContext).toHaveBeenCalledOnce();
    unmount();
  });

  it('without WebGL2 it degrades to jelly-on-CSS instead of nothing', async () => {
    setGlassTheme(true);
    const { stage, bubble } = setup({ webgl: false });
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull(); // no GPU tier
    expect(bubble.dataset.nekoJelly).toBe('press'); // but the press gesture works
    expect(bubble.dataset.glass).toBe('free'); // CSS fallback layers tagged
    unmount();
    expect(bubble.dataset.nekoJelly).toBeUndefined();
  });

  it('mounts the WebGL tier + jelly when a glass theme is active', async () => {
    setGlassTheme(true);
    const { stage, bubble, contexts, env } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {}); // flush the IntersectionObserver lease microtask
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    expect(stage.dataset.liquidGlass).toBe('webgl'); // renderer reached 'ready'
    expect(stage.classList.contains('neko-lg-ready')).toBe(true);
    expect(bubble.dataset.glass).toBe('free');
    expect(bubble.dataset.nekoJelly).toBe('press'); // jelly press physics active
    const canvas = stage.querySelector('.neko-liquid-glass-canvas') as HTMLCanvasElement;
    await act(async () => { env.driver.step(); });
    expect(contexts?.get(canvas)?.backgroundDraws()).toBeGreaterThan(0);
    expect(contexts?.get(canvas)?.copyDraws()).toBeGreaterThan(0);
    expect(contexts?.get(canvas)?.isContextLost()).toBe(false);
    unmount();
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull(); // canvas removed
    expect(bubble.dataset.glass).toBeUndefined(); // tags removed
    expect(bubble.dataset.nekoJelly).toBeUndefined();
  });

  it('restores jelly registration when a tagged bubble leaves and returns', async () => {
    setGlassTheme(true);
    const { stage, bubble } = setup({ webgl: false });
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(bubble.dataset.glass).toBe('free');
    expect(bubble.dataset.nekoJelly).toBe('press');

    bubble.remove();
    await tick();
    expect(bubble.dataset.glass).toBeUndefined();
    expect(bubble.dataset.nekoJelly).toBeUndefined();

    stage.append(bubble);
    await tick();
    expect(bubble.dataset.glass).toBe('free');
    expect(bubble.dataset.nekoJelly).toBe('press');
    unmount();
  });

  it('the localStorage opt-out keeps even a glass theme on the CSS tier', () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    fetchMock.mockRejectedValue(new Error('offline'));
    const { stage, bubble } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, true));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    expect(bubble.dataset.nekoJelly).toBeUndefined();
  });

  it('the backend preference overrides stale localStorage from another partition', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '1');
    fetchMock.mockResolvedValue({
      ok: true, json: async () => ({ webgl_enabled: false, webgl_configured: true }),
    });
    const { stage, bubble } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(fetchMock).toHaveBeenCalledWith('/api/theme-packages/webgl', expect.any(Object));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    expect(bubble.dataset.nekoJelly).toBeUndefined();
  });

  it('accepts a recovered GET after an offline fallback and effect remount', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    let gets = 0;
    fetchMock.mockImplementation(async () => {
      gets += 1;
      if (gets === 1) throw Error('offline');
      return { ok: true, json: async () => ({ webgl_enabled: true, webgl_configured: true }) };
    });
    const { stage } = setup();
    const stageRef = { current: stage };
    const { rerender, unmount } = renderHook(
      ({ enabled }) => useLiquidGlass(stageRef, enabled),
      { initialProps: { enabled: true } },
    );
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();

    rerender({ enabled: false });
    rerender({ enabled: true });
    await act(async () => {});
    expect(gets).toBe(3);
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    unmount();
  });

  it('consumes initial and changed WebGL SSE state across partitions', async () => {
    setGlassTheme(true);
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(sources).toHaveLength(1);
    expect(sources[0].url).toBe('/api/theme-packages/changes');
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    act(() => sources[0].emit('webgl', JSON.stringify({ webgl_enabled: false })));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    act(() => sources[0].emit('webgl', JSON.stringify({ webgl_enabled: true })));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    unmount();
    expect(sources[0].close).toHaveBeenCalledOnce();
  });

  it('does not re-enable an explicit off when localStorage is unavailable', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('blocked', 'SecurityError');
    });
    setGlassTheme(true);
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    act(() => channels[0].emit('off'));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    document.documentElement.setAttribute('data-theme', 'dark');
    await tick();
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    act(() => channels[0].emit('on'));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    unmount();
  });

  it('keeps an optimistic off after the five-second confirmation window expires', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('blocked', 'SecurityError');
    });
    setGlassTheme(true);
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    act(() => channels[0].emit('off'));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 5100));
    });
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    unmount();
  }, 10000);

  it('reschedules optimistic confirmation after the surface remounts', async () => {
    setGlassTheme(true);
    const { stage } = setup();
    fetchMock.mockResolvedValue({
      ok: true,
      json: async () => ({ webgl_enabled: true, webgl_configured: true }),
    });
    const { rerender, unmount } = renderHook(
      ({ enabled }) => useLiquidGlass({ current: stage }, enabled),
      { initialProps: { enabled: true } },
    );
    await act(async () => {});
    const initialFetches = fetchMock.mock.calls.length;
    act(() => channels[0].emit('off'));
    rerender({ enabled: false });
    rerender({ enabled: true });
    const remountFetches = fetchMock.mock.calls.length;
    expect(remountFetches).toBeGreaterThan(initialFetches); // remount startup read
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 5100));
    });
    expect(fetchMock.mock.calls.length).toBeGreaterThan(remountFetches); // plus optimistic confirmation
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    unmount();
  }, 10000);

  it('keeps the optimistic choice pending when confirmation fails so a remount retries', async () => {
    setGlassTheme(true);
    const { stage } = setup({ webgl: false });
    const stageRef = { current: stage };
    let gets = 0;
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/theme-packages/webgl' && !options?.method) {
        gets += 1;
        if (gets === 2) throw Error('offline');
      }
      return { ok: true, json: async () => ({ webgl_enabled: true, webgl_configured: true }) };
    });
    const { rerender, unmount } = renderHook(
      ({ enabled }) => useLiquidGlass(stageRef, enabled),
      { initialProps: { enabled: true } },
    );
    await act(async () => {});

    vi.useFakeTimers();
    try {
      act(() => channels[0].emit('off'));
      await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
      expect(gets).toBe(2); // the confirmation GET failed

      rerender({ enabled: false });
      rerender({ enabled: true });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      // The two remount GETs plus a re-armed confirmation. Promoting the
      // failed probe to remote state would have cleared the override and
      // skipped the latter.
      expect(gets).toBe(5);
    } finally {
      vi.useRealTimers();
    }
    unmount();
  });

  it('ignores a stale initial GET after an optimistic same-partition off', async () => {
    let resolveFetch!: (value: unknown) => void;
    fetchMock.mockReturnValue(new Promise(resolve => { resolveFetch = resolve; }));
    setGlassTheme(true);
    const { stage } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, true));
    act(() => channels[0].emit('off'));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    await act(async () => {
      resolveFetch({
        ok: true, json: async () => ({ webgl_enabled: true, webgl_configured: true }),
      });
    });
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
  });

  it('ignores an older GET when an authoritative SSE snapshot arrived first', async () => {
    let resolveFetch!: (value: unknown) => void;
    fetchMock.mockReturnValue(new Promise(resolve => { resolveFetch = resolve; }));
    setGlassTheme(true);
    const { stage } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, true));
    act(() => sources[0].emit('webgl', JSON.stringify({ webgl_enabled: false })));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    await act(async () => {
      resolveFetch({
        ok: true, json: async () => ({ webgl_enabled: true, webgl_configured: true }),
      });
    });
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
  });

  it('ignores an optimistic confirmation GET after a newer SSE revision', async () => {
    let resolveConfirmation!: (value: unknown) => void;
    fetchMock
      .mockResolvedValueOnce({
        ok: true, json: async () => ({ webgl_enabled: true, webgl_configured: true }),
      })
      .mockReturnValueOnce(new Promise(resolve => { resolveConfirmation = resolve; }));
    setGlassTheme(true);
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(fetchMock).toHaveBeenCalledTimes(1);

    vi.useFakeTimers();
    try {
      act(() => channels[0].emit('off'));
      expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
      await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
      expect(fetchMock).toHaveBeenCalledTimes(2);

      act(() => sources[0].emit('webgl', JSON.stringify({ webgl_enabled: true })));
      act(() => sources[0].emit('webgl', JSON.stringify({ webgl_enabled: true })));
      expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
      await act(async () => {
        resolveConfirmation({
          ok: true, json: async () => ({ webgl_enabled: false, webgl_configured: true }),
        });
      });
      expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
    unmount();
  });

  it('migrates a previous-release localStorage opt-out into an unconfigured backend', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    const puts: Array<{ body: unknown; headers: unknown }> = [];
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/config/page_config') {
        return { ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) };
      }
      if (options?.method === 'PUT') {
        puts.push({ body: JSON.parse(String(options.body)), headers: options.headers });
        return { ok: true };
      }
      return {
        ok: true,
        json: async () => ({ webgl_enabled: true, webgl_configured: false }),
      };
    });
    const { stage } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/theme-packages/webgl?only_if_unconfigured=1', expect.objectContaining({ method: 'PUT' }),
    );
    expect(puts).toEqual([{
      body: { webgl_enabled: false },
      headers: expect.objectContaining({ 'X-CSRF-Token': 'csrf' }),
    }]);
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
  });

  it('adopts the configured remote choice when a migration loses the race', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    let gets = 0;
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/config/page_config') {
        return { ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) };
      }
      if (url === '/api/theme-packages/webgl?only_if_unconfigured=1' && options?.method === 'PUT') {
        return { ok: false, status: 409 };
      }
      if (url === '/api/theme-packages/webgl' && !options?.method) {
        gets += 1;
        return {
          ok: true,
          json: async () => gets === 1
            ? { webgl_enabled: true, webgl_configured: false }
            : { webgl_enabled: true, webgl_configured: true },
        };
      }
      throw Error(`unexpected request: ${url}`);
    });
    const { stage } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(gets).toBe(2);
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
  });

  it('resumes an interrupted migration after the effect remounts', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    let configCalls = 0;
    let resolveFirstConfig!: (value: unknown) => void;
    const puts: unknown[] = [];
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/config/page_config') {
        configCalls += 1;
        if (configCalls === 1) {
          return new Promise(resolve => { resolveFirstConfig = resolve; });
        }
        return { ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) };
      }
      if (options?.method === 'PUT') {
        puts.push(JSON.parse(String(options.body)));
        return { ok: true };
      }
      return { ok: true, json: async () => ({ webgl_enabled: true, webgl_configured: false }) };
    });
    const { stage } = setup();
    const stageRef = { current: stage };
    const { rerender, unmount } = renderHook(
      ({ enabled }) => useLiquidGlass(stageRef, enabled),
      { initialProps: { enabled: true } },
    );
    await act(async () => {});
    expect(configCalls).toBe(1);

    rerender({ enabled: false });
    rerender({ enabled: true });
    await act(async () => {});
    expect(configCalls).toBe(2);
    expect(puts).toEqual([{ webgl_enabled: false }]);

    // The aborted effect's late CSRF response must not send the old PUT too.
    await act(async () => {
      resolveFirstConfig({ ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) });
    });
    expect(puts).toEqual([{ webgl_enabled: false }]);
    unmount();
  });

  it('does not let an unconfigured optimistic confirmation invalidate a pending migration', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    let resolveConfig!: (value: unknown) => void;
    let gets = 0;
    const puts: unknown[] = [];
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/config/page_config') {
        return new Promise(resolve => { resolveConfig = resolve; });
      }
      if (options?.method === 'PUT') {
        puts.push(JSON.parse(String(options.body)));
        return { ok: true };
      }
      gets += 1;
      if (gets === 1) throw Error('offline');
      return {
        ok: true,
        json: async () => ({ webgl_enabled: true, webgl_configured: false }),
      };
    });
    vi.useFakeTimers();
    try {
      const { stage } = setup();
      const stageRef = { current: stage };
      const { rerender, unmount } = renderHook(
        ({ enabled }) => useLiquidGlass(stageRef, enabled),
        { initialProps: { enabled: true } },
      );
      await act(async () => {});
      expect(gets).toBe(1);
      rerender({ enabled: false });
      rerender({ enabled: true });
      await act(async () => {});
      const beforeExpiry = gets;
      await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
      expect(gets).toBe(beforeExpiry + 1); // the optimistic expiry really issued its GET
      expect(puts).toEqual([]); // still waiting for CSRF
      await act(async () => {
        resolveConfig({ ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) });
      });
      expect(puts).toEqual([{ webgl_enabled: false }]);
      expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
      unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it('still invalidates a pending migration when a configured remote update arrives', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    let resolveConfig!: (value: unknown) => void;
    const puts: unknown[] = [];
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/config/page_config') {
        return new Promise(resolve => { resolveConfig = resolve; });
      }
      if (options?.method === 'PUT') {
        puts.push(JSON.parse(String(options.body)));
        return { ok: true };
      }
      return {
        ok: true,
        json: async () => ({ webgl_enabled: true, webgl_configured: false }),
      };
    });
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});

    act(() => sources[0].emit('webgl', JSON.stringify({
      webgl_enabled: false, webgl_configured: true,
    })));
    await act(async () => {
      resolveConfig({ ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) });
    });
    expect(puts).toEqual([]);
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    unmount();
  });

  it('lets a configured initial SSE snapshot replace a pending migration fallback', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    let resolveConfig!: (value: unknown) => void;
    const puts: unknown[] = [];
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/config/page_config') {
        return new Promise(resolve => { resolveConfig = resolve; });
      }
      if (options?.method === 'PUT') {
        puts.push(JSON.parse(String(options.body)));
        return { ok: true };
      }
      return {
        ok: true,
        json: async () => ({ webgl_enabled: true, webgl_configured: false }),
      };
    });
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();

    // This is the stream's first snapshot, but it is configured and therefore
    // authoritative over the old localStorage value being migrated.
    act(() => sources[0].emit('webgl', JSON.stringify({
      webgl_enabled: true, webgl_configured: true,
    })));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    await act(async () => {
      resolveConfig({ ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) });
    });
    expect(puts).toEqual([]);
    unmount();
  });

  it('lets a configured confirmation GET replace a pending migration fallback', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    let resolveConfig!: (value: unknown) => void;
    let gets = 0;
    const puts: unknown[] = [];
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/config/page_config') {
        return new Promise(resolve => { resolveConfig = resolve; });
      }
      if (options?.method === 'PUT') {
        puts.push(JSON.parse(String(options.body)));
        return { ok: true };
      }
      gets += 1;
      if (gets === 1) throw Error('offline');
      return {
        ok: true,
        json: async () => gets <= 3
          ? { webgl_enabled: true, webgl_configured: false }
          : { webgl_enabled: true, webgl_configured: true },
      };
    });
    const { stage } = setup();
    const stageRef = { current: stage };
    const { rerender, unmount } = renderHook(
      ({ enabled }) => useLiquidGlass(stageRef, enabled),
      { initialProps: { enabled: true } },
    );
    await act(async () => {});

    // The offline fallback seeded remote state. The remount's unconfigured GET
    // then starts a migration, which arms the five-second confirmation read.
    vi.useFakeTimers();
    try {
      rerender({ enabled: false });
      rerender({ enabled: true });
      await act(async () => {});
      expect(gets).toBe(3); // startup read plus both sides of the surface remount
      expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();

      await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
      expect(gets).toBe(4);
      expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
      await act(async () => {
        resolveConfig({ ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) });
      });
      expect(puts).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
    unmount();
  });

  it('does not send the migration PUT after a newer local selection arrives', async () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    let resolveConfig!: (value: unknown) => void;
    const puts: unknown[] = [];
    fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
      if (url === '/api/config/page_config') {
        return new Promise(resolve => { resolveConfig = resolve; });
      }
      if (options?.method === 'PUT') {
        puts.push(JSON.parse(String(options.body)));
        return { ok: true };
      }
      return { ok: true, json: async () => ({ webgl_enabled: true, webgl_configured: false }) };
    });
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();

    act(() => channels[0].emit('on'));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    await act(async () => {
      resolveConfig({ ok: true, json: async () => ({ autostart_csrf_token: 'csrf' }) });
    });
    expect(puts).toEqual([]);
    unmount();
  });

  it('a non-full surface (enabled=false) never mounts', () => {
    setGlassTheme(true);
    const { stage, bubble } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, false));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    expect(bubble.dataset.nekoJelly).toBeUndefined();
  });

  it('switching the theme in-page mounts and unmounts the glass tier', async () => {
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    setGlassTheme(true);
    document.documentElement.setAttribute('data-theme', 'dark'); // theme attr flip re-evaluates
    await tick();
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    setGlassTheme(false);
    document.documentElement.setAttribute('data-theme', 'light');
    await tick();
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull(); // torn down again
    unmount();
  });

  it('refreshes artwork once when data-theme changes', async () => {
    setGlassTheme(true);
    const { stage } = setup();
    const setScene = vi.spyOn(GlassRenderer.prototype, 'setScene');
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    setScene.mockClear();

    document.documentElement.setAttribute('data-theme', 'dark');
    await tick();
    expect(setScene).toHaveBeenCalledTimes(1);
    unmount();
  });

  it('turning the effects toggle off unmounts the WebGL tier (link reload path)', async () => {
    // Simulate the theme stylesheet <link>: the settings page flips
    // effects_enabled → the backend re-renders active.css with
    // --nts-theme-effects: 0 → the link reloads → its 'load' event makes the
    // hook re-evaluate the gate.
    const sheet = document.createElement('link');
    sheet.id = 'neko-theme-package';
    document.head.append(sheet);
    cleanups.push(() => sheet.remove());
    const reloadSheet = () => sheet.dispatchEvent(new Event('load'));
    const { stage } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    setGlassTheme(true);
    reloadSheet();
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    document.documentElement.style.setProperty('--nts-theme-effects', '0');
    reloadSheet();
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    document.documentElement.style.setProperty('--nts-theme-effects', '1');
    reloadSheet();
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    unmount();
  });

  it('refreshes artwork on sheet load without letting the old image upload again', async () => {
    class FakeImage {
      static instances: FakeImage[] = [];
      complete = false;
      naturalWidth = 0;
      naturalHeight = 0;
      decoding = '';
      src = '';
      private listeners = { load: new Set<() => void>(), error: new Set<() => void>() };

      constructor() { FakeImage.instances.push(this); }
      addEventListener(type: 'load' | 'error', listener: () => void) {
        this.listeners[type].add(listener);
      }
      emitLoad() {
        this.complete = true;
        this.naturalWidth = 10;
        this.naturalHeight = 10;
        for (const listener of [...this.listeners.load]) listener();
        this.listeners.load.clear();
      }
    }
    vi.stubGlobal('Image', FakeImage);
    vi.stubGlobal('Path2D', class {
      moveTo() {}
      bezierCurveTo() {}
      lineTo() {}
      closePath() {}
    });
    const sheet = document.createElement('link');
    sheet.id = 'neko-theme-package';
    document.head.append(sheet);
    cleanups.push(() => sheet.remove());
    setGlassTheme(true);
    document.documentElement.style.setProperty('--nts-chat-bg-image', 'url("/hook-old-theme.png")');
    cleanups.push(() => document.documentElement.style.removeProperty('--nts-chat-bg-image'));
    const { stage } = setup();
    const webglContext = vi.mocked(HTMLCanvasElement.prototype.getContext).getMockImplementation()!;
    const gradient = { addColorStop: vi.fn() };
    const context2d = {
      createLinearGradient: vi.fn(() => gradient),
      createRadialGradient: vi.fn(() => gradient),
      fillRect: vi.fn(),
      save: vi.fn(),
      restore: vi.fn(),
      clip: vi.fn(),
      stroke: vi.fn(),
      fill: vi.fn(),
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D;
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockImplementation(function (
      this: HTMLCanvasElement, type: string,
    ) {
      return type === '2d' ? context2d : webglContext.call(this, type);
    } as typeof HTMLCanvasElement.prototype.getContext);
    const setScene = vi.spyOn(GlassRenderer.prototype, 'setScene');
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {});
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    expect(stage.dataset.liquidGlass).toBe('webgl');
    expect(setScene).toHaveBeenCalled();
    expect(vi.mocked(HTMLCanvasElement.prototype.getContext)).toHaveBeenCalledWith('2d');
    expect(FakeImage.instances).toHaveLength(1);
    setScene.mockClear();

    document.documentElement.style.setProperty('--nts-chat-bg-image', 'url("/hook-new-theme.png")');
    act(() => sheet.dispatchEvent(new Event('load')));
    expect(FakeImage.instances).toHaveLength(2);
    expect(setScene).toHaveBeenCalledOnce(); // the replacement artwork uploads

    setScene.mockClear();
    act(() => FakeImage.instances[0].emitLoad());
    expect(setScene).not.toHaveBeenCalled(); // retired artwork is unsubscribed
    act(() => FakeImage.instances[1].emitLoad());
    expect(setScene).toHaveBeenCalledOnce(); // new artwork keeps its notification
    unmount();
  });
});
