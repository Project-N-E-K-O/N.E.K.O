/**
 * useLiquidGlass — mounts the Lens WebGL2 liquid-glass renderer on the full
 * chat window. The canvas sits behind the DOM (z-index -1) and paints the
 * scene plus every `[data-glass]` lens; the CSS only transparents its own
 * glass layers once the renderer reports `ready`, so the theme package's CSS
 * fallback stays intact whenever WebGL is off, unavailable, or suspended.
 *
 * Mounting is theme-gated: the GPU tier (and the jelly press gestures) only
 * engage while a glass theme package is active — a theme that emits
 * --nts-glass-lens on :root. The stock look never changes behind a user's
 * back; localStorage remains the opt-out.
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

/**
 * True while a glass theme package is active AND its extra glass effects are
 * switched on. Theme packages emit their glass knobs on :root
 * (theme_packages.py maps glass.lens to --nts-glass-lens) together with the
 * backend-generated --nts-theme-effects marker, which mirrors the
 * "additional glass and animation effects" toggle. No default stylesheet
 * defines either variable, so the gate needs both: a non-empty lens value
 * means "a glass theme opted in", a resolved --nts-theme-effects of 1 means
 * "the user asked for the advanced layer" (effects off keeps the WebGL tier
 * and the CSS advanced layer off together).
 */
export function glassThemeActive(root: Element = document.documentElement): boolean {
  try {
    const styles = getComputedStyle(root);
    const effects = styles.getPropertyValue('--nts-theme-effects').trim();
    if (effects !== '1') return false;
    return styles.getPropertyValue('--nts-glass-lens').trim() !== '';
  } catch {
    return false;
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
  renderer: GlassRenderer | null;
  jelly: JellyPressController;
  canvas: HTMLCanvasElement | null;
  tagObserver: MutationObserver | null;
  abort: AbortController;
  destroy(): void;
}

/**
 * Mount the liquid-glass stack. `webgl` controls the GPU tier only: without
 * WebGL2 the jelly press physics still mount on the CSS fallback tier (the
 * controller accepts a null renderer), matching the CSS tier's contract.
 */
function mountLiquidGlass(stage: HTMLElement, webgl: boolean): LiquidGlassHandle {
  const canvas = webgl ? document.createElement('canvas') : null;
  if (canvas) {
    canvas.className = 'neko-liquid-glass-canvas';
    canvas.setAttribute('aria-hidden', 'true');
    stage.prepend(canvas);
  }
  try {
    return buildLiquidGlass(stage, canvas);
  } catch (error) {
    // Never leave an orphan canvas or stale stage classes behind.
    canvas?.remove();
    stage.classList.remove('neko-lg-ready', 'neko-lg-fallback');
    delete stage.dataset.liquidGlass;
    throw error;
  }
}

function buildLiquidGlass(stage: HTMLElement, canvas: HTMLCanvasElement | null): LiquidGlassHandle {
  const theme = readGlassSceneTheme(document);
  let renderer: GlassRenderer | null = null;
  if (canvas) {
    renderer = new GlassRenderer(canvas, stage, {
      artwork: paintThemeScene(theme, () => renderer?.setScene('theme')),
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
  }
  // 0.70 matches Lens tokens.motion.elasticity (jelly.js default, tokens.js
  // motion.elasticity, app.js state.elasticity/100 all agree on 0.70).
  const jelly = new JellyPressController(renderer, { intensity: 0.7 });
  const abort = new AbortController();
  const { signal } = abort;
  let tagObserver: MutationObserver | null = null;
  let themeObserver: MutationObserver | null = null;
  try {
    const applyTheme = () => renderer?.set({
      dark: nextTheme.dark,
      refraction: Math.max(0.55, nextTheme.refraction),
      dispersion: nextTheme.dispersion,
      blur: nextTheme.blur,
    });
    let nextTheme = theme;
    renderer?.setMotionSource(jelly);
    // The theme scene is idle-friendly: it only redraws inside wake windows.
    // Entering it right away avoids the renderer default ('aurora') running a
    // permanent 60fps wave.
    renderer?.setScene('theme');
    applyTheme();
    // Track jelly registrations so lenses removed from the DOM (virtualized
    // away, edited out) do not keep spring bodies and stale pointerdown
    // listeners alive forever.
    const registered = new Set<HTMLElement>();
    const registerJelly = (element: HTMLElement) => {
      registered.add(element);
      jelly.register(element);
    };
    tagGlassSurfaces(stage, { registerJelly });
    tagObserver = new MutationObserver(() => {
      tagGlassSurfaces(stage, { registerJelly });
      for (const element of registered) {
        if (!stage.contains(element)) {
          jelly.unregister(element);
          registered.delete(element);
        }
      }
    });
    tagObserver.observe(stage, { subtree: true, childList: true });
    // Re-read the theme package variables whenever the active stylesheet or
    // dark mode changes (theme-packages.js reloads the <link> on selection).
    const stylesheet = document.getElementById('neko-theme-package');
    stylesheet?.addEventListener('load', refreshTheme, { signal });
    themeObserver = new MutationObserver(refreshTheme);
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    function refreshTheme() {
      nextTheme = readGlassSceneTheme(document);
      applyTheme();
      if (!renderer) return;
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
        tagObserver?.disconnect();
        themeObserver?.disconnect();
        for (const element of jellyElements(stage)) jelly.unregister(element);
        jelly.destroy();
        untagGlassSurfaces(stage);
        delete stage.dataset.liquidGlass;
        stage.classList.remove('neko-lg-ready', 'neko-lg-fallback');
        renderer?.destroy();
        canvas?.remove();
      },
    };
  } catch (error) {
    // A mount that threw halfway (renderer built, tagging half done) must
    // not leak GPU state, observers or listeners into the fallback tier.
    abort.abort();
    tagObserver?.disconnect();
    themeObserver?.disconnect();
    jelly.destroy();
    untagGlassSurfaces(stage);
    renderer?.destroy();
    canvas?.remove();
    stage.classList.remove('neko-lg-ready', 'neko-lg-fallback');
    delete stage.dataset.liquidGlass;
    throw error;
  }
}

/**
 * Mount on the full chat window only, and only while a glass theme package
 * is active. No WebGL2 degrades to jelly-on-CSS rather than nothing.
 */
export function useLiquidGlass(stageRef: RefObject<HTMLElement | null>, enabled: boolean): void {
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    let handle: LiquidGlassHandle | null = null;
    const channel = typeof BroadcastChannel !== 'undefined'
      ? new BroadcastChannel(LIQUID_GLASS_CHANNEL)
      : null;
    const sheetAbort = new AbortController();
    // Theme activity can flip at any moment (package selection reloads the
    // <link>, data-theme toggles dark mode): re-evaluate the mount each time.
    const wantGlass = () => enabled && readLiquidGlassEnabled() && glassThemeActive();
    const syncMount = () => {
      if (wantGlass() && !handle) {
        try {
          handle = mountLiquidGlass(stage, supportsLiquidGlass());
        } catch (error) {
          console.warn('Liquid glass mount failed, keeping CSS fallback.', error);
        }
      } else if (!wantGlass() && handle) {
        handle.destroy();
        handle = null;
      }
    };
    // Register the toggle listeners even when currently disabled, so a
    // window opened while the switch is off still receives later 'on'
    // broadcasts (the mount itself stays gated on the full-surface mode).
    const toggle = (on: boolean) => {
      if (!on) {
        handle?.destroy();
        handle = null;
        return;
      }
      syncMount();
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
    const onSheetChange = () => syncMount();
    const listenSheet = () => {
      document.getElementById('neko-theme-package')
        ?.addEventListener('load', onSheetChange, { signal: sheetAbort.signal });
    };
    listenSheet();
    // The theme <link> may (re)appear after this effect first ran.
    const sheetArrival = new MutationObserver(listenSheet);
    sheetArrival.observe(document.head, { childList: true, subtree: true });
    const themeAttrObserver = new MutationObserver(onSheetChange);
    themeAttrObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    syncMount();
    return () => {
      sheetAbort.abort();
      sheetArrival.disconnect();
      themeAttrObserver.disconnect();
      channel?.removeEventListener('message', onChannelMessage);
      channel?.close();
      window.removeEventListener('storage', onStorage);
      handle?.destroy();
      handle = null;
    };
  }, [stageRef, enabled]);
}
