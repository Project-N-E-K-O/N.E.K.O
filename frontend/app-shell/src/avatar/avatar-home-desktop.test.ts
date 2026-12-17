import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import vm from 'node:vm';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { APP_SHELL_REGISTRY_GLOBAL, createAppShellRegistry } from '../runtime-registry';
import {
  AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN,
  AVATAR_UI_BUTTONS_HOME_EXTRAS_REQUIRED_GLOBALS,
  registerAvatarUiButtonsHomeExtrasDomain,
} from './home-extras';
import {
  AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN,
  AVATAR_UI_BUTTONS_DESKTOP_WINDOW_REQUIRED_GLOBALS,
  registerAvatarUiButtonsDesktopWindowDomain,
} from './desktop-window';

interface BuildModule {
  buildAllEntries(options?: {
    watch?: boolean;
    outDir?: string;
    logLevel?: string;
  }): Promise<string[]>;
}

interface EventTargetLike {
  addEventListener(type: string, handler: (...args: unknown[]) => void): void;
  removeEventListener(type: string, handler: (...args: unknown[]) => void): void;
  dispatchEvent(event: { type: string; detail?: unknown }): boolean;
  getListenerCount(type: string): number;
}

function createEventTarget(): EventTargetLike {
  const listeners = new Map<string, Array<(...args: unknown[]) => void>>();
  return {
    addEventListener(type, handler) {
      const list = listeners.get(type) ?? [];
      list.push(handler);
      listeners.set(type, list);
    },
    removeEventListener(type, handler) {
      const list = listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(handler);
      if (idx !== -1) list.splice(idx, 1);
    },
    dispatchEvent(event) {
      const list = listeners.get(event.type) ?? [];
      for (const handler of list.slice()) {
        handler(event);
      }
      return true;
    },
    getListenerCount(type) {
      return (listeners.get(type) ?? []).length;
    },
  };
}

function createAvatarSandbox(options?: {
  withDragGlobals?: boolean;
  omitDragGlobals?: ReadonlyArray<string>;
  withSensingContext?: boolean;
}) {
  const winTarget = createEventTarget();
  const docTarget = createEventTarget();
  const sensingSubscribers = new Set<(fact: unknown) => void>();
  const dragCalls: Array<{ fn: string; args: unknown[] }> = [];
  let nextTimerId = 1;
  const timers = new Map<number, () => void>();
  let nextRafId = 1;
  const rafs = new Map<number, (ts: number) => void>();

  const docObj: Record<string, unknown> = Object.assign({} as Record<string, unknown>, docTarget, {
    readyState: 'complete',
    hidden: false,
    visibilityState: 'visible',
    currentScript: null as unknown,
    documentElement: {
      clientWidth: 1280,
      clientHeight: 720,
      style: {},
    },
    body: {
      appendChild: (node: unknown) => node,
      removeChild: (node: unknown) => node,
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
    createElement: (tag: string) => ({
      tagName: tag.toUpperCase(),
      style: {},
      className: '',
      setAttribute: () => {},
      getAttribute: () => null,
      removeAttribute: () => {},
      appendChild: (node: unknown) => node,
    }),
  });

  const winObj: Record<string, unknown> & EventTargetLike = Object.assign({} as Record<string, unknown>, winTarget, {
    document: docObj,
    location: { href: 'http://127.0.0.1:48911/', pathname: '/' },
    innerWidth: 1280,
    innerHeight: 720,
    screenX: 0,
    screenY: 0,
    devicePixelRatio: 1,
    navigator: { userAgent: 'Vitest' },
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    matchMedia: () => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    }),
    getComputedStyle: () => ({ transformOrigin: '50px 50px', width: '100px', height: '100px' }),
    setTimeout: (fn: () => void) => {
      const id = nextTimerId++;
      timers.set(id, fn);
      return id;
    },
    clearTimeout: (id: number) => {
      timers.delete(id);
    },
    requestAnimationFrame: (fn: (ts: number) => void) => {
      const id = nextRafId++;
      rafs.set(id, fn);
      return id;
    },
    cancelAnimationFrame: (id: number) => {
      rafs.delete(id);
    },
    MutationObserver: class {
      observe() {}
      disconnect() {}
    },
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
    console,
  });

  if (options?.withSensingContext) {
    winObj.nekoDesktopWindowSensingContext = {
      getCurrent: () => null,
      subscribe(listener: (fact: unknown) => void) {
        sensingSubscribers.add(listener);
        return () => sensingSubscribers.delete(listener);
      },
    };
  }

  const omit = new Set(options?.omitDragGlobals ?? []);
  const sandboxGlobals: Record<string, unknown> = {
    window: winObj,
    self: winObj,
    document: docObj,
    console,
    setTimeout: winObj.setTimeout,
    clearTimeout: winObj.clearTimeout,
    requestAnimationFrame: winObj.requestAnimationFrame,
    cancelAnimationFrame: winObj.cancelAnimationFrame,
    MutationObserver: winObj.MutationObserver,
    ResizeObserver: winObj.ResizeObserver,
    performance: { now: () => 1000 },
  };

  if (options?.withDragGlobals !== false) {
    const dragBridges: Record<string, (...args: unknown[]) => unknown> = {
      _createNekoIdleDragSampleSession: (...args: unknown[]) => {
        dragCalls.push({ fn: '_createNekoIdleDragSampleSession', args });
        return { samples: [], moved: false };
      },
      _recordNekoIdleDragSample: (...args: unknown[]) => {
        dragCalls.push({ fn: '_recordNekoIdleDragSample', args });
      },
      _getNekoIdleDragReleaseVelocity: (...args: unknown[]) => {
        dragCalls.push({ fn: '_getNekoIdleDragReleaseVelocity', args });
        return { vx: 0, vy: 0 };
      },
    };
    for (const [name, impl] of Object.entries(dragBridges)) {
      if (!omit.has(name)) {
        winObj[name] = impl;
        sandboxGlobals[name] = impl;
      }
    }
  }

  winObj.window = winObj;
  winObj.self = winObj;
  winObj.globalThis = winObj;

  const context = vm.createContext(sandboxGlobals);
  return {
    context,
    win: winObj,
    doc: docObj,
    dragCalls,
    sensingSubscribers,
    getWinListenerCount: (type: string) => winTarget.getListenerCount(type),
  };
}

describe('avatar home-extras and desktop-window app-shell domain contracts (1B-C4a)', () => {
  let tempOutDir = '';
  let petCode = '';
  let chatCode = '';
  let initCode = '';

  beforeAll(async () => {
    const scriptDir = path.dirname(fileURLToPath(import.meta.url));
    const buildScriptUrl = pathToFileURL(
      path.resolve(scriptDir, '../../scripts/build.mjs'),
    ).href;
    const buildMod = (await import(buildScriptUrl)) as unknown as BuildModule;
    tempOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-avatar-c4a-test-'));
    await buildMod.buildAllEntries({ outDir: tempOutDir, logLevel: 'silent' });
    petCode = fs.readFileSync(path.join(tempOutDir, 'neko-pet-shell.iife.js'), 'utf8');
    chatCode = fs.readFileSync(path.join(tempOutDir, 'neko-chat-shell.iife.js'), 'utf8');
    initCode = fs.readFileSync(path.join(tempOutDir, 'init.js'), 'utf8');
  }, 60_000);

  afterAll(() => {
    if (tempOutDir && fs.existsSync(tempOutDir)) {
      fs.rmSync(tempOutDir, { recursive: true, force: true });
    }
  });

  it('declares exact required globals and fails fast on missing idle-playground drag bridge', () => {
    expect(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN).toBe('avatar-ui-buttons-home-extras');
    expect(AVATAR_UI_BUTTONS_HOME_EXTRAS_REQUIRED_GLOBALS).toEqual([]);
    expect(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN).toBe('avatar-ui-buttons-desktop-window');
    expect(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_REQUIRED_GLOBALS).toEqual([
      '_createNekoIdleDragSampleSession',
      '_recordNekoIdleDragSample',
      '_getNekoIdleDragReleaseVelocity',
    ]);

    const host: Record<string, unknown> = {};
    const registry = createAppShellRegistry(host);
    registerAvatarUiButtonsHomeExtrasDomain(registry);
    registerAvatarUiButtonsDesktopWindowDomain(registry);

    expect(registry.hasDomain(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN)).toBe(true);
    expect(registry.hasDomain(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(true);
    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN)).toBe(false);
    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(false);

    expect(() => registry.initDomain(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toThrow(
      /Domain "avatar-ui-buttons-desktop-window" missing required global\(s\): _createNekoIdleDragSampleSession, _recordNekoIdleDragSample, _getNekoIdleDragReleaseVelocity/,
    );
    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(false);
  });

  it('neko-pet-shell.iife.js evaluates on bare window={} with strictly zero side effects and chat-shell stays isolated', () => {
    const barePetWindow: Record<string, unknown> = {};
    barePetWindow.window = barePetWindow;
    const petCtx = vm.createContext({ window: barePetWindow });

    expect(() => vm.runInContext(petCode, petCtx)).not.toThrow();

    const petRegistry = barePetWindow[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(petRegistry).toBeDefined();
    expect(petRegistry.hasDomain(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN)).toBe(true);
    expect(petRegistry.hasDomain(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(true);
    expect(petRegistry.isDomainInitialized(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN)).toBe(false);
    expect(petRegistry.isDomainInitialized(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(false);

    for (const globalName of [
      'NekoCollisionDeformation',
      'NekoEdgePeekController',
      'NekoCatEdgeLift',
      'NekoCatArtInput',
      'NekoDesktopWindowGravity',
      'NekoDesktopWindowInteractions',
      'NekoDesktopWindowDoorWalk',
      'NekoDesktopWindowTopEdgePerch',
      'NekoDesktopWindowEdgePeek',
    ]) {
      expect(barePetWindow[globalName], `unexpected top-level global ${globalName}`).toBeUndefined();
    }
    expect(Object.keys(barePetWindow).sort()).toEqual([APP_SHELL_REGISTRY_GLOBAL, 'window']);

    // Chat shell must NOT register the home-only avatar domains.
    const bareChatWindow: Record<string, unknown> = {};
    bareChatWindow.window = bareChatWindow;
    const chatCtx = vm.createContext({ window: bareChatWindow });
    expect(() => vm.runInContext(chatCode, chatCtx)).not.toThrow();
    const chatRegistry = bareChatWindow[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(chatRegistry.hasDomain(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN)).toBe(false);
    expect(chatRegistry.hasDomain(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(false);
  });

  it('activates avatar-ui-buttons-home-extras via init.js with all 4 APIs and enforces idempotency', () => {
    const env = createAvatarSandbox({ withDragGlobals: false, withSensingContext: false });
    vm.runInContext(petCode, env.context);
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN)).toBe(false);

    env.doc.currentScript = { dataset: { initDomain: AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN } };
    vm.runInContext(initCode, env.context);

    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN)).toBe(true);

    const deformation = env.win.NekoCollisionDeformation as Record<string, unknown>;
    const edgePeek = env.win.NekoEdgePeekController as Record<string, unknown>;
    const edgeLift = env.win.NekoCatEdgeLift as Record<string, unknown>;
    const artInput = env.win.NekoCatArtInput as Record<string, unknown>;

    expect(typeof deformation?.computeCollisionDeformation).toBe('function');
    expect(typeof deformation?.beginCollisionDeformation).toBe('function');
    expect(typeof deformation?.renderCollisionDeformation).toBe('function');
    expect(typeof deformation?.clearCollisionDeformation).toBe('function');
    expect(typeof deformation?.isCollisionDeformationActive).toBe('function');
    expect(typeof edgePeek?.begin).toBe('function');
    expect(typeof edgePeek?.shouldBlockReturnBallDrag).toBe('function');
    expect(typeof edgeLift?.prepare).toBe('function');
    expect(typeof artInput?.attach).toBe('function');
    expect(typeof artInput?.nativeRects).toBe('function');

    const sample = (
      deformation.computeCollisionDeformation as (arg: Record<string, unknown>) => { active: boolean }
    )({
      direction: 'down',
      impactVelocityChange: 600,
      elapsedMs: 0,
    });
    expect(sample.active).toBe(true);

    const mousemoveCount = env.getWinListenerCount('mousemove');
    expect(mousemoveCount).toBeGreaterThan(0);

    // Idempotent second activation returns false and does not duplicate listeners.
    expect(registry.initDomain(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN)).toBe(false);
    expect(env.getWinListenerCount('mousemove')).toBe(mousemoveCount);
  });

  it('rejects avatar-ui-buttons-desktop-window via init.js when any idle-playground drag global is missing', () => {
    const env = createAvatarSandbox({
      withDragGlobals: true,
      omitDragGlobals: ['_recordNekoIdleDragSample'],
      withSensingContext: true,
    });
    vm.runInContext(petCode, env.context);
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;

    env.doc.currentScript = { dataset: { initDomain: AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN } };
    expect(() => vm.runInContext(initCode, env.context)).toThrow(
      /Domain "avatar-ui-buttons-desktop-window" missing required global\(s\): _recordNekoIdleDragSample/,
    );
    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(false);
    expect(env.win.NekoDesktopWindowGravity).toBeUndefined();
    expect(env.win.NekoDesktopWindowInteractions).toBeUndefined();
    expect(env.sensingSubscribers.size).toBe(0);
  });

  it('activates avatar-ui-buttons-desktop-window cleanly as no-op in web mode without sensing context', () => {
    const env = createAvatarSandbox({ withDragGlobals: true, withSensingContext: false });
    vm.runInContext(petCode, env.context);
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;

    env.doc.currentScript = { dataset: { initDomain: AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN } };
    expect(() => vm.runInContext(initCode, env.context)).not.toThrow();

    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(true);
    expect(env.win.NekoDesktopWindowGravity).toBeUndefined();
    expect(env.win.NekoDesktopWindowInteractions).toBeUndefined();
    expect(env.win.NekoDesktopWindowDoorWalk).toBeUndefined();
    expect(env.win.NekoDesktopWindowTopEdgePerch).toBeUndefined();
    expect(env.win.NekoDesktopWindowEdgePeek).toBeUndefined();
    expect(registry.initDomain(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(false);
  });

  it('activates avatar-ui-buttons-desktop-window in strict order in Electron mode and exercises the 12-base-JS drag bridge', () => {
    const env = createAvatarSandbox({ withDragGlobals: true, withSensingContext: true });
    vm.runInContext(petCode, env.context);
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;

    env.doc.currentScript = { dataset: { initDomain: AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN } };
    vm.runInContext(initCode, env.context);

    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(true);
    expect(env.win.NekoDesktopWindowGravity).toBeDefined();
    expect(env.win.NekoDesktopWindowInteractions).toBeDefined();
    expect(env.win.NekoDesktopWindowDoorWalk).toBeDefined();
    expect(env.win.NekoDesktopWindowTopEdgePerch).toBeDefined();
    expect(env.win.NekoDesktopWindowEdgePeek).toBeDefined();

    // Coordinator must have initialized before top-edge and edge-peek runners so both register.
    const interactions = env.win.NekoDesktopWindowInteractions as {
      getState: () => { registeredKinds: readonly string[] };
    };
    const registeredKinds = [...interactions.getState().registeredKinds].sort();
    expect(registeredKinds).toEqual([
      'desktop-window-edge-peek',
      'desktop-window-top-edge',
    ]);

    // Verify transition bridge to 12 retained base JS drag-sample globals.
    const fakeContainer = {
      getBoundingClientRect: () => ({ left: 100, top: 120, width: 96, height: 96 }),
    };
    env.win.dispatchEvent({
      type: 'neko:return-ball-manual-move',
      detail: {
        container: fakeContainer,
        reason: 'return-ball-drag-start',
        source: 'native-return-ball',
        dragSessionId: 1,
      },
    });
    expect(env.dragCalls.some((c) => c.fn === '_createNekoIdleDragSampleSession')).toBe(true);
    expect(env.dragCalls.some((c) => c.fn === '_recordNekoIdleDragSample')).toBe(true);

    // Idempotent second activation returns false and does not duplicate listeners.
    const manualMoveListeners = env.getWinListenerCount('neko:return-ball-manual-move');
    expect(manualMoveListeners).toBeGreaterThan(0);
    expect(registry.initDomain(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN)).toBe(false);
    expect(env.getWinListenerCount('neko:return-ball-manual-move')).toBe(manualMoveListeners);
  });
});
