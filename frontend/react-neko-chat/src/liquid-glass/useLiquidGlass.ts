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
 * back; the backend WebGL preference is authoritative across Electron storage
 * partitions, with localStorage/BroadcastChannel as the optimistic local path.
 */

import { useEffect, useRef, type RefObject } from 'react';
import { GlassRenderer } from './renderer';
import { JellyPressController } from './jelly';
import { glassMaterialFromTheme, paintThemeScene, readGlassSceneTheme } from './scene';
import { jellyElements, tagGlassSurfaces, untagGlassSurfaces } from './tagging';

export const LIQUID_GLASS_STORAGE_KEY = 'neko.liquidGlass.webgl';
export const LIQUID_GLASS_CHANNEL = 'neko:liquid-glass';
let lastKnownLiquidGlassPreference: boolean | undefined;

function readStoredLiquidGlassPreference(): boolean | null {
  try {
    const stored = window.localStorage?.getItem(LIQUID_GLASS_STORAGE_KEY);
    if (stored == null) {
      lastKnownLiquidGlassPreference = undefined;
      return null;
    }
    lastKnownLiquidGlassPreference = stored !== '0';
    return lastKnownLiquidGlassPreference;
  } catch {
    return lastKnownLiquidGlassPreference ?? null;
  }
}

export function readLiquidGlassEnabled(): boolean {
  return readStoredLiquidGlassPreference() ?? true;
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
  // confirmed-support result lets remounts skip the throwaway context. A
  // probe context is always released; a negative result remains retryable.
  if (supportsCache === true) return true;
  let context: WebGL2RenderingContext | null = null;
  try {
    context = document.createElement('canvas').getContext('webgl2') as WebGL2RenderingContext | null;
  } catch {
    // A blocked/unsupported probe is retried on the next mount attempt.
  }
  const supported = !!context
    && typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && typeof IntersectionObserver !== 'undefined'
    && typeof ResizeObserver !== 'undefined'
    && typeof MutationObserver !== 'undefined';
  if (supported) supportsCache = true;
  try {
    context?.getExtension('WEBGL_lose_context')?.loseContext();
  } catch {
    // Best-effort release; never turn a capability probe into a page error.
  }
  return supported;
}
let supportsCache: boolean | null = null;

function isElectronHost(): boolean {
  const shell = (window as unknown as {
    electronShell?: { openExternal?: unknown };
  }).electronShell;
  return !!shell && typeof shell.openExternal === 'function';
}

/** Test-only reset so capability-cache tests do not depend on file order. */
export function resetLiquidGlassSupportCacheForTests(): void {
  supportsCache = null;
  lastKnownLiquidGlassPreference = undefined;
}

interface LiquidGlassHandle {
  renderer: GlassRenderer | null;
  jelly: JellyPressController;
  canvas: HTMLCanvasElement | null;
  tagObserver: MutationObserver | null;
  abort: AbortController;
  refreshTheme(): void;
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
        ...glassMaterialFromTheme(theme),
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
  let tagObserver: MutationObserver | null = null;
  try {
    let nextTheme = theme;
    const applyTheme = () => renderer?.set({
      ...glassMaterialFromTheme(nextTheme),
      dark: nextTheme.dark,
    });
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
          // tagGlassSurfaces skips already-tagged nodes. Drop our metadata
          // with the registration so a virtualized bubble that is inserted
          // again is tagged and receives a fresh jelly body.
          delete element.dataset.glass;
          element.removeAttribute('data-neko-lg-tagged');
        }
      }
    });
    tagObserver.observe(stage, { subtree: true, childList: true });
    // The effect owns the stylesheet/data-theme observers so it can re-check
    // mount gating before asking a surviving handle to refresh its artwork.
    function refreshTheme() {
      nextTheme = readGlassSceneTheme(document);
      applyTheme();
      if (!renderer) return;
      // The artwork closure captured the theme at mount time; rebuild it so a
      // theme-package switch repaints the WebGL scene with the new variables.
      // Retire the previous image listener first: a late load from the old
      // theme must not upload another scene over the newly selected artwork.
      renderer.artwork?.dispose?.();
      renderer.artwork = paintThemeScene(nextTheme, () => renderer.setScene('theme'));
      renderer.setScene('theme');
    }
    return {
      renderer,
      jelly,
      canvas,
      tagObserver,
      abort,
      refreshTheme,
      destroy() {
        abort.abort();
        tagObserver?.disconnect();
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
  // These refs survive effect re-runs (full-surface toggles, stage changes), so
  // an explicit off cannot be lost when localStorage is unavailable.
  const localPreference = useRef<boolean | null>(null);
  const remotePreference = useRef<boolean | null>(null);
  // A fallback value is enough to render while offline, but it must not make
  // a later GET look stale. Requests capture this revision so only an actual
  // remote update during the request invalidates their response.
  const remoteRevision = useRef(0);
  const selectionVersion = useRef(0);
  const optimisticPreference = useRef<boolean | null>(null);
  const optimisticSource = useRef<'local' | 'migration' | null>(null);
  const optimisticUntil = useRef(0);
  const explicitLocalPreference = useRef<boolean | null>(null);
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    if (localPreference.current === null) {
      explicitLocalPreference.current = readStoredLiquidGlassPreference();
      localPreference.current = explicitLocalPreference.current ?? true;
    }
    let handle: LiquidGlassHandle | null = null;
    let disposed = false;
    const channel = typeof BroadcastChannel !== 'undefined'
      ? new BroadcastChannel(LIQUID_GLASS_CHANNEL)
      : null;
    const sheetAbort = new AbortController();
    const fetchAbort = new AbortController();
    let source: EventSource | null = null;
    let optimisticTimer: ReturnType<typeof setTimeout> | null = null;
    const preference = () => optimisticPreference.current
      ?? remotePreference.current
      ?? localPreference.current
      ?? true;
    // Theme activity can flip at any moment (package selection reloads the
    // <link>, data-theme toggles dark mode): re-evaluate the mount each time.
    const wantGlass = () => enabled && preference() && glassThemeActive();
    const syncMount = () => {
      const wanted = wantGlass();
      if (wanted && !handle) {
        try {
          handle = mountLiquidGlass(stage, supportsLiquidGlass());
        } catch (error) {
          console.warn('Liquid glass mount failed, keeping CSS fallback.', error);
        }
      } else if (!wanted && handle) {
        handle.destroy();
        handle = null;
      }
    };
    const clearOptimistic = () => {
      optimisticPreference.current = null;
      optimisticSource.current = null;
      if (optimisticTimer !== null) clearTimeout(optimisticTimer);
      optimisticTimer = null;
    };
    const scheduleOptimisticExpiry = () => {
      if (optimisticTimer !== null) clearTimeout(optimisticTimer);
      optimisticTimer = null;
      if (optimisticPreference.current === null || remotePreference.current === null) return;
      const requested = optimisticPreference.current;
      const deadline = optimisticUntil.current;
      const requestRevision = remoteRevision.current;
      optimisticTimer = setTimeout(() => {
        optimisticTimer = null;
        if (disposed || optimisticPreference.current !== requested || optimisticUntil.current !== deadline) return;
        // Browser tabs have no SSE stream. Before the optimistic broadcast is
        // allowed to expire, confirm the value the settings page persisted;
        // otherwise the stale startup GET silently wins five seconds later.
        void (async () => {
          try {
            const response = await fetch('/api/theme-packages/webgl', {
              cache: 'no-store', signal: fetchAbort.signal,
            });
            if (!response.ok) throw Error('failed');
            const state = await response.json();
            if (typeof state.webgl_enabled !== 'boolean') throw Error('failed');
            if (remoteRevision.current !== requestRevision) return;
            if (disposed || optimisticPreference.current !== requested || optimisticUntil.current !== deadline) return;
            // An unconfigured backend's default is not an authoritative
            // confirmation. In particular, do not invalidate the CSRF/PUT
            // migration that is still carrying the old localStorage choice.
            if (state.webgl_configured === false && optimisticSource.current === 'migration') return;
            if (state.webgl_enabled === requested || optimisticSource.current === 'migration') {
              // A configured backend supersedes a pending migration. Apply its
              // value authoritatively even when it differs from the old local
              // choice, and retire the migration's optimistic override.
              applyRemote(state.webgl_enabled, true, false);
            } else {
              // The settings write may have failed while the backend still
              // reports the old value. Keep the user's explicit same-partition
              // choice for this session instead of reviving the stale state.
              remotePreference.current = state.webgl_enabled;
              remoteRevision.current += 1;
              syncMount();
            }
            return;
          } catch {
            // If confirmation is unavailable, keep the latest same-partition
            // choice for this session instead of reverting to a known-stale
            // startup snapshot. A failed probe is not authoritative remote
            // state, so leave the optimistic override pending for a later
            // remount/GET/SSE snapshot to reconcile it.
          }
        })();
      }, Math.max(0, deadline - Date.now()));
    };
    const applyRemote = (value: boolean, authoritative = false, initial = false) => {
      if (disposed) return;
      remotePreference.current = value;
      remoteRevision.current += 1;
      if (optimisticPreference.current === value
          || (authoritative && (!initial || optimisticSource.current === 'migration'))) {
        // A configured initial SSE snapshot is authoritative over a migration
        // fallback, but must not erase a newer same-partition local choice.
        clearOptimistic();
        lastKnownLiquidGlassPreference = value;
      } else if (optimisticPreference.current === null) {
        lastKnownLiquidGlassPreference = value;
      }
      syncMount();
      // A failed local PUT must not leave a stale optimistic override forever.
      // Keep it only until the deadline (or until a later authoritative event).
      scheduleOptimisticExpiry();
    };
    const applyLocal = (value: boolean) => {
      selectionVersion.current += 1;
      localPreference.current = value;
      optimisticPreference.current = value;
      optimisticSource.current = 'local';
      lastKnownLiquidGlassPreference = value;
      optimisticUntil.current = Date.now() + 5000;
      syncMount();
      scheduleOptimisticExpiry();
    };
    // Register the toggle listeners even when currently disabled, so a
    // window opened while the switch is off still receives later 'on'
    // broadcasts (the mount itself stays gated on the full-surface mode).
    const onChannelMessage = (event: MessageEvent) => {
      if (event.data === 'off') applyLocal(false);
      if (event.data === 'on') applyLocal(true);
    };
    channel?.addEventListener('message', onChannelMessage);
    const onStorage = (event: StorageEvent) => {
      if (event.key !== LIQUID_GLASS_STORAGE_KEY) return;
      applyLocal((event.newValue ?? '1') !== '0');
    };
    window.addEventListener('storage', onStorage);
    const onSheetChange = () => {
      // Loading the active stylesheet can close the theme gate. Tear down
      // first, and only refresh artwork if a live handle survived that check.
      syncMount();
      if (handle) handle.refreshTheme();
    };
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
    const loadRemote = async () => {
      const requestRevision = remoteRevision.current;
      try {
        const response = await fetch('/api/theme-packages/webgl', {
          cache: 'no-store', signal: fetchAbort.signal,
        });
        if (!response.ok) throw Error('failed');
        const state = await response.json();
        if (typeof state.webgl_enabled === 'boolean') {
          // An SSE snapshot may have arrived while this GET was in flight.
          // Never overwrite that authoritative state with an older response.
          if (disposed || remoteRevision.current !== requestRevision) return;
          const local = explicitLocalPreference.current;
          const resumableMigration = optimisticSource.current === 'migration'
            && optimisticPreference.current === local;
          if (state.webgl_configured === false && local !== null
              && (optimisticPreference.current === null || resumableMigration)) {
            // Migrate the previous release's localStorage opt-out before the
            // backend's default-on can silently re-enable an existing user.
            // A remount can interrupt the CSRF wait; retry that migration when
            // no newer local selection has replaced it.
            const migrationSelection = selectionVersion.current;
            optimisticPreference.current = local;
            optimisticSource.current = 'migration';
            optimisticUntil.current = Date.now() + 5000;
            syncMount();
            scheduleOptimisticExpiry();
            try {
              const config = await fetch('/api/config/page_config', { cache: 'no-store', signal: fetchAbort.signal });
              const token = (await config.json()).autostart_csrf_token;
              if (!config.ok || !token) throw Error('failed');
              if (disposed || remoteRevision.current !== requestRevision
                  || selectionVersion.current !== migrationSelection) return;
              const saved = await fetch('/api/theme-packages/webgl?only_if_unconfigured=1', {
                method: 'PUT', cache: 'no-store', signal: fetchAbort.signal,
                headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token },
                body: JSON.stringify({ webgl_enabled: local }),
              });
              if (saved.status === 409) {
                const current = await fetch('/api/theme-packages/webgl', {
                  cache: 'no-store', signal: fetchAbort.signal,
                });
                if (!current.ok) throw Error('failed');
                const state = await current.json();
                if (disposed || remoteRevision.current !== requestRevision
                    || selectionVersion.current !== migrationSelection) return;
                if (state.webgl_configured !== true || typeof state.webgl_enabled !== 'boolean') {
                  throw Error('failed');
                }
                applyRemote(state.webgl_enabled, true, true);
                return;
              }
              if (!saved.ok) throw Error('failed');
              if (disposed || remoteRevision.current !== requestRevision
                  || selectionVersion.current !== migrationSelection) return;
              applyRemote(local, true, true);
            } catch {
              if (disposed || remoteRevision.current !== requestRevision
                  || selectionVersion.current !== migrationSelection) return;
              // Keep the migration's local fallback rendered, but do not
              // promote a failed CSRF/PUT request to confirmed remote state.
              // A later effect can retry while the backend is unconfigured.
            }
          } else {
            applyRemote(state.webgl_enabled, false, true);
          }
        }
      } catch {
        // Static previews/offline hosts retain the local preference. A live
        // EventSource can still reconcile the authoritative value later.
        if (!disposed && remotePreference.current === null) {
          applyRemote(localPreference.current ?? true);
        }
      }
    };
    void loadRemote();
    // Browser tabs share BroadcastChannel/storage and the persisted GET/PUT
    // preference. Electron's full-chat window lives in another partition, so
    // it is the only host that needs a long-lived server-sent event stream.
    if (isElectronHost() && typeof EventSource === 'function') {
      try {
        source = new EventSource('/api/theme-packages/changes');
        let receivedInitialWebGL = false;
        source.addEventListener('webgl', event => {
          try {
            const state = JSON.parse((event as MessageEvent).data);
            if (typeof state.webgl_enabled === 'boolean') {
              // An unconfigured backend reports its default, not an
              // authoritative choice. Let the GET migrate the old local value.
              if (state.webgl_configured === false && explicitLocalPreference.current !== null) return;
              const initial = !receivedInitialWebGL;
              receivedInitialWebGL = true;
              applyRemote(state.webgl_enabled, true, initial);
            }
          } catch {
            // Ignore malformed events; the next snapshot/change reconciles.
          }
        });
      } catch {
        source = null;
      }
    }
    syncMount();
    // A full↔compact remount aborts the confirmation GET and clears its timer.
    // Re-arm the same optimistic deadline so a local choice cannot become an
    // unconfirmed override that silently wins forever.
    scheduleOptimisticExpiry();
    return () => {
      disposed = true;
      fetchAbort.abort();
      source?.close();
      if (optimisticTimer !== null) clearTimeout(optimisticTimer);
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
