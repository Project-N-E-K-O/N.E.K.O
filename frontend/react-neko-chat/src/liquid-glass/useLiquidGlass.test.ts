import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, renderHook } from '@testing-library/react';
import { createMockGL, installEnvironment, mockRect, stubWebGL } from './test-support';
import {
  glassThemeActive,
  LIQUID_GLASS_CHANNEL,
  LIQUID_GLASS_STORAGE_KEY,
  readLiquidGlassEnabled,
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
  const tick = () => new Promise(resolve => setTimeout(resolve, 0));

  afterEach(() => {
    cleanup();
    for (const fn of cleanups.splice(0)) { try { fn(); } catch { /* ignore */ } }
    document.documentElement.style.removeProperty('--nts-glass-lens');
    document.documentElement.removeAttribute('data-theme');
    window.localStorage.removeItem(LIQUID_GLASS_STORAGE_KEY);
    vi.unstubAllGlobals();
  });

  function setup({ webgl = true } = {}) {
    // autoActivateIO: the renderer's IntersectionObserver lease fires on
    // observe() like a real one would, so startGPU runs without a manual call.
    const env = installEnvironment({ autoActivateIO: true });
    if (webgl) stubWebGL(createMockGL(env.driver));
    else vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    const stage = document.createElement('div');
    const bubble = document.createElement('div');
    bubble.className = 'message-bubble';
    stage.append(bubble);
    document.body.append(stage);
    mockRect(stage, 0, 0, 800, 600);
    mockRect(bubble, 100, 100, 200, 60);
    cleanups.push(() => stage.remove());
    return { env, stage, bubble };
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

  it('without WebGL2 it degrades to jelly-on-CSS instead of nothing', async () => {
    // NOTE: must run before any WebGL-positive test — supportsLiquidGlass()
    // caches positive probes (a capability, not health), while negative
    // probes are always re-run.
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
    const { stage, bubble } = setup();
    const { unmount } = renderHook(() => useLiquidGlass({ current: stage }, true));
    await act(async () => {}); // flush the IntersectionObserver lease microtask
    expect(stage.querySelector('.neko-liquid-glass-canvas')).not.toBeNull();
    expect(stage.dataset.liquidGlass).toBe('webgl'); // renderer reached 'ready'
    expect(bubble.dataset.glass).toBe('free');
    expect(bubble.dataset.nekoJelly).toBe('press'); // jelly press physics active
    unmount();
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull(); // canvas removed
    expect(bubble.dataset.glass).toBeUndefined(); // tags removed
    expect(bubble.dataset.nekoJelly).toBeUndefined();
  });

  it('the localStorage opt-out keeps even a glass theme on the CSS tier', () => {
    setGlassTheme(true);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    const { stage, bubble } = setup();
    renderHook(() => useLiquidGlass({ current: stage }, true));
    expect(stage.querySelector('.neko-liquid-glass-canvas')).toBeNull();
    expect(bubble.dataset.nekoJelly).toBeUndefined();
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
});
