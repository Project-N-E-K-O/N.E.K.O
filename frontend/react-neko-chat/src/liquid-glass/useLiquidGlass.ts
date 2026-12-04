/**
 * useLiquidGlass — mounts the Lens WebGL2 liquid-glass renderer on the full
 * chat window. The canvas sits behind the DOM (z-index -1) and paints the
 * scene plus every `[data-glass]` lens; the CSS only transparents its own
 * glass layers once the renderer reports `ready`, so the theme package's CSS
 * fallback stays intact whenever WebGL is off, unavailable, or suspended.
 */

import { useEffect, type RefObject } from 'react';
import { GlassRenderer } from './renderer';
import { JellyPressController } from './jelly';
import { paintThemeScene, readGlassSceneTheme } from './scene';
import { jellyElements, tagGlassSurfaces, untagGlassSurfaces } from './tagging';

export const LIQUID_GLASS_STORAGE_KEY = 'neko.liquidGlass.webgl';
export const LIQUID_GLASS_CHANNEL = 'neko:liquid-glass';

export function readLiquidGlassEnabled(): boolean {
  try {
    return (window.localStorage?.getItem(LIQUID_GLASS_STORAGE_KEY) ?? '1') !== '0';
  } catch {
    return true;
  }
}

function supportsLiquidGlass(): boolean {
  // Cache only positive results: a failed probe is cheap to retry (relevant
  // after an in-page context loss killed every WebGL2 context), while a
  // confirmed-support result lets remounts skip the throwaway context.
  if (supportsCache === true) return true;
  const supported = typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && typeof IntersectionObserver !== 'undefined'
    && typeof ResizeObserver !== 'undefined'
    && typeof MutationObserver !== 'undefined'
    && (() => {
      try {
        return !!document.createElement('canvas').getContext('webgl2');
      } catch {
        return false;
      }
    })();
  supportsCache = supported;
  return supported;
}
let supportsCache: boolean | null = null;

interface LiquidGlassHandle {
  renderer: GlassRenderer;
  jelly: JellyPressController;
  canvas: HTMLCanvasElement;
  tagObserver: MutationObserver;
  abort: AbortController;
  destroy(): void;
}

function mountLiquidGlass(stage: HTMLElement): LiquidGlassHandle {
  const canvas = document.createElement('canvas');
  canvas.className = 'neko-liquid-glass-canvas';
  canvas.setAttribute('aria-hidden', 'true');
  stage.prepend(canvas);
  let handle: LiquidGlassHandle;
  try {
    handle = buildLiquidGlass(stage, canvas);
  } catch (error) {
    // Never leave an orphan canvas or stale stage classes behind.
    canvas.remove();
    stage.classList.remove('neko-lg-ready', 'neko-lg-fallback');
    delete stage.dataset.liquidGlass;
    throw error;
  }
  return handle;
}

function buildLiquidGlass(stage: HTMLElement, canvas: HTMLCanvasElement): LiquidGlassHandle {
  const theme = readGlassSceneTheme(document);
  const applyTheme = () => renderer.set({
    dark: nextTheme.dark,
    refraction: Math.max(0.55, nextTheme.refraction),
    dispersion: nextTheme.dispersion,
  });
  let nextTheme = theme;
  const renderer = new GlassRenderer(canvas, stage, {
    artwork: paintThemeScene(theme, () => renderer.setScene('theme')),
    settings: {
      refraction: Math.max(0.55, theme.refraction),
      dispersion: theme.dispersion,
      blur: theme.blur,
      dark: theme.dark,
    },
    onState: state => {
      if (state === 'ready') stage.dataset.liquidGlass = 'webgl';
      else delete stage.dataset.liquidGlass;
    },
  });
  // 0.70 matches Lens tokens.motion.elasticity (jelly.js default, tokens.js
  // motion.elasticity, app.js state.elasticity/100 all agree on 0.70).
  const jelly = new JellyPressController(renderer, { intensity: 0.7 });
  renderer.setMotionSource(jelly);
  // The theme scene is idle-friendly: it only redraws inside wake windows.
  // Entering it right away avoids the renderer default ('aurora') running a
  // permanent 60fps wave.
  renderer.setScene('theme');
  applyTheme();
  const registerJelly = (element: HTMLElement) => jelly.register(element);
  tagGlassSurfaces(stage, { registerJelly });
  const tagObserver = new MutationObserver(() => {
    tagGlassSurfaces(stage, { registerJelly });
  });
  tagObserver.observe(stage, { subtree: true, childList: true });
  const abort = new AbortController();
  const { signal } = abort;
  // Re-read the theme package variables whenever the active stylesheet or
  // dark mode changes (theme-packages.js reloads the <link> on selection).
  const stylesheet = document.getElementById('neko-theme-package');
  stylesheet?.addEventListener('load', refreshTheme, { signal });
  const themeObserver = new MutationObserver(refreshTheme);
  themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  function refreshTheme() {
    nextTheme = readGlassSceneTheme(document);
    applyTheme();
    // The artwork closure captured the theme at mount time; rebuild it so a
    // theme-package switch repaints the WebGL scene with the new variables.
    renderer.artwork = paintThemeScene(nextTheme, () => renderer.setScene('theme'));
    renderer.setScene('theme');
  }
  return {
    renderer,
    jelly,
    canvas,
    tagObserver,
    abort,
    destroy() {
      abort.abort();
      tagObserver.disconnect();
      themeObserver.disconnect();
      for (const element of jellyElements(stage)) jelly.unregister(element);
      jelly.destroy();
      untagGlassSurfaces(stage);
      delete stage.dataset.liquidGlass;
      stage.classList.remove('neko-lg-ready', 'neko-lg-fallback');
      renderer.destroy();
      canvas.remove();
    },
  };
}

/** Mount on the full chat window only. No-op without WebGL2 or when toggled off. */
export function useLiquidGlass(stageRef: RefObject<HTMLElement | null>, enabled: boolean): void {
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    let handle: LiquidGlassHandle | null = null;
    const channel = typeof BroadcastChannel !== 'undefined'
      ? new BroadcastChannel(LIQUID_GLASS_CHANNEL)
      : null;
    // Register the toggle listeners even when currently disabled, so a
    // window opened while the switch is off still receives later 'on'
    // broadcasts (the mount itself stays gated on the full-surface mode).
    const toggle = (on: boolean) => {
      if (!on) {
        handle?.destroy();
        handle = null;
        return;
      }
      if (!handle && enabled && readLiquidGlassEnabled() && supportsLiquidGlass()) {
        try {
          handle = mountLiquidGlass(stage);
        } catch (error) {
          console.warn('Liquid glass mount failed, keeping CSS fallback.', error);
        }
      }
    };
    const onChannelMessage = (event: MessageEvent) => {
      if (event.data === 'off') toggle(false);
      if (event.data === 'on') toggle(true);
    };
    channel?.addEventListener('message', onChannelMessage);
    const onStorage = (event: StorageEvent) => {
      if (event.key !== LIQUID_GLASS_STORAGE_KEY) return;
      toggle((event.newValue ?? '1') !== '0');
    };
    window.addEventListener('storage', onStorage);
    if (enabled && readLiquidGlassEnabled() && supportsLiquidGlass()) {
      try {
        handle = mountLiquidGlass(stage);
      } catch (error) {
        console.warn('Liquid glass mount failed, keeping CSS fallback.', error);
      }
    }
    return () => {
      channel?.removeEventListener('message', onChannelMessage);
      channel?.close();
      window.removeEventListener('storage', onStorage);
      handle?.destroy();
      handle = null;
    };
  }, [stageRef, enabled]);
}
