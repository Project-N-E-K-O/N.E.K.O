import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import vm from 'node:vm';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { APP_SHELL_REGISTRY_GLOBAL, createAppShellRegistry } from '../runtime-registry';
import {
  CAT_RESOURCE_REGISTRY_DOMAIN,
  CAT_RESOURCE_REGISTRY_REQUIRED_GLOBALS,
  createNekoCatResourceRegistry,
  registerCatResourceRegistryDomain,
} from './cat-resource-registry';
import {
  AVATAR_UI_BUTTONS_BASE_DOMAIN,
  AVATAR_UI_BUTTONS_BASE_REQUIRED_GLOBALS,
  registerAvatarUiButtonsBaseDomain,
} from './floating-controls';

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

function createMockElement(tagName: string, byId: Map<string, any>) {
  const attrs = new Map<string, string>();
  const classes = new Set<string>();
  const children: any[] = [];
  const listeners = createEventTarget();
  let _id = '';

  const styleMap = new Map<string, string>();
  const style: Record<string, any> = {
    setProperty(k: string, v: string) {
      styleMap.set(String(k), String(v));
    },
    removeProperty(k: string) {
      styleMap.delete(String(k));
    },
    getPropertyValue(k: string): string {
      return styleMap.get(String(k)) ?? '';
    },
  };

  const el: any = {
    tagName: tagName.toUpperCase(),
    style,
    dataset: {},
    children,
    parentNode: null as any,
    classList: {
      add(...names: string[]) {
        names.forEach((n) => classes.add(n));
      },
      remove(...names: string[]) {
        names.forEach((n) => classes.delete(n));
      },
      contains(n: string) {
        return classes.has(n);
      },
      toggle(n: string, force?: boolean) {
        if (force === true) {
          classes.add(n);
          return true;
        }
        if (force === false) {
          classes.delete(n);
          return false;
        }
        if (classes.has(n)) {
          classes.delete(n);
          return false;
        }
        classes.add(n);
        return true;
      },
    },
    get id() {
      return _id;
    },
    set id(val: string) {
      if (_id && byId.get(_id) === el) byId.delete(_id);
      _id = String(val || '');
      if (_id) byId.set(_id, el);
    },
    setAttribute(k: string, v: string) {
      attrs.set(k, String(v));
      if (k === 'id') this.id = String(v);
    },
    getAttribute(k: string) {
      if (k === 'id') return _id || null;
      return attrs.has(k) ? attrs.get(k)! : null;
    },
    removeAttribute(k: string) {
      attrs.delete(k);
    },
    appendChild(child: any) {
      child.parentNode = el;
      children.push(child);
      return child;
    },
    removeChild(child: any) {
      const idx = children.indexOf(child);
      if (idx !== -1) children.splice(idx, 1);
      child.parentNode = null;
      if (child.id && byId.get(child.id) === child) byId.delete(child.id);
      return child;
    },
    remove() {
      if (el.parentNode && typeof el.parentNode.removeChild === 'function') {
        el.parentNode.removeChild(el);
      }
      if (_id && byId.get(_id) === el) byId.delete(_id);
    },
    querySelector(sel: string) {
      if (sel.startsWith('.')) {
        const cls = sel.slice(1);
        for (const c of children) {
          if (String(c.className || '').split(/\s+/).includes(cls) || c.classList?.contains?.(cls)) {
            return c;
          }
          const nested = c.querySelector?.(sel);
          if (nested) return nested;
        }
      }
      return null;
    },
    querySelectorAll() {
      return [];
    },
    closest(sel: string) {
      const suffixMatch = /^\[id\$="([^"]+)"\]$/.exec(sel.trim());
      let cur: any = el;
      while (cur) {
        if (suffixMatch && typeof cur.id === 'string' && cur.id.endsWith(suffixMatch[1])) {
          return cur;
        }
        if (sel.startsWith('#') && cur.id === sel.slice(1)) {
          return cur;
        }
        if (
          sel.startsWith('.') &&
          (String(cur.className || '').split(/\s+/).includes(sel.slice(1)) ||
            cur.classList?.contains?.(sel.slice(1)))
        ) {
          return cur;
        }
        cur = cur.parentNode;
      }
      return null;
    },
    getBoundingClientRect() {
      return { left: 0, top: 0, width: 64, height: 64, right: 64, bottom: 64 };
    },
    addEventListener: listeners.addEventListener,
    removeEventListener: listeners.removeEventListener,
    dispatchEvent: listeners.dispatchEvent,
    getListenerCount: listeners.getListenerCount,
  };
  return el;
}

function createBaseSandbox(options?: {
  initialGroup?: string;
  sessionGroup?: string;
  sessionControl?: any;
}) {
  const winTarget = createEventTarget();
  const docTarget = createEventTarget();
  const byId = new Map<string, any>();
  const storageMap = new Map<string, string>();
  const sessionMap = new Map<string, string>();
  if (options?.sessionGroup) {
    sessionMap.set('neko:cat-resource-group', options.sessionGroup);
  }
  let reloadCount = 0;
  let nextTimerId = 1;
  const timers = new Map<number, () => void>();
  let nextRafId = 1;
  const rafs = new Map<number, (ts: number) => void>();

  const body = createMockElement('body', byId);
  const head = createMockElement('head', byId);

  const docObj: Record<string, any> = Object.assign({} as Record<string, any>, docTarget, {
    readyState: 'complete',
    hidden: false,
    visibilityState: 'visible',
    currentScript: null as any,
    head,
    body,
    documentElement: {
      clientWidth: 1280,
      clientHeight: 720,
      style: {},
    },
    getElementById: (id: string) => byId.get(id) ?? null,
    querySelector: (sel: string) => {
      const m = /^#([A-Za-z0-9_-]+)$/.exec(sel.trim());
      return m ? (byId.get(m[1]) ?? null) : null;
    },
    querySelectorAll: (sel: string) => {
      const found: any[] = [];
      for (const part of sel.split(',')) {
        const m = /^#([A-Za-z0-9_-]+)$/.exec(part.trim());
        if (m) {
          const hit = byId.get(m[1]);
          if (hit) found.push(hit);
        }
      }
      return found;
    },
    createElement: (tag: string) => createMockElement(tag, byId),
    createElementNS: (_ns: string, tag: string) => createMockElement(tag, byId),
  });

  const winObj: Record<string, any> & EventTargetLike = Object.assign({} as Record<string, any>, winTarget, {
    document: docObj,
    APP_VERSION: 'unit-test-v1',
    location: {
      href: 'http://127.0.0.1:48911/card_maker',
      pathname: '/card_maker',
      reload() {
        reloadCount += 1;
      },
    },
    innerWidth: 1280,
    innerHeight: 720,
    screenX: 0,
    screenY: 0,
    devicePixelRatio: 1,
    navigator: { userAgent: 'Vitest' },
    localStorage: {
      getItem: (k: string) => (storageMap.has(k) ? storageMap.get(k)! : null),
      setItem: (k: string, v: string) => {
        storageMap.set(k, String(v));
      },
      removeItem: (k: string) => {
        storageMap.delete(k);
      },
    },
    sessionStorage: {
      getItem: (k: string) => (sessionMap.has(k) ? sessionMap.get(k)! : null),
      setItem: (k: string, v: string) => {
        sessionMap.set(k, String(v));
      },
      removeItem: (k: string) => {
        sessionMap.delete(k);
      },
    },
    matchMedia: () => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    }),
    getComputedStyle: () => ({ transformOrigin: '50px 50px', width: '64px', height: '64px', display: 'block' }),
    setTimeout: (fn: () => void) => {
      const id = nextTimerId++;
      timers.set(id, fn);
      return id;
    },
    clearTimeout: (id: number) => {
      timers.delete(id);
    },
    setInterval: () => nextTimerId++,
    clearInterval: () => {},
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
    CustomEvent: class CustomEventMock {
      type: string;
      detail: any;
      constructor(type: string, init?: { detail?: any }) {
        this.type = type;
        this.detail = init?.detail;
      }
    },
    Image: class {
      src = '';
    },
    Audio: class {
      src: string;
      preload = '';
      volume = 1;
      constructor(src: string) {
        this.src = src;
      }
      addEventListener() {}
      pause() {}
      play() {
        return Promise.resolve();
      }
    },
    console,
  });

  if (options?.initialGroup) {
    winObj.__nekoCatResourceGroup = options.initialGroup;
  }
  if (options?.sessionControl !== undefined) {
    winObj.nekoSessionControl = options.sessionControl;
  }

  winObj.window = winObj;
  winObj.self = winObj;
  winObj.globalThis = winObj;

  const sandboxGlobals: Record<string, any> = {
    window: winObj,
    self: winObj,
    document: docObj,
    URL,
    console,
    setTimeout: winObj.setTimeout,
    clearTimeout: winObj.clearTimeout,
    setInterval: winObj.setInterval,
    clearInterval: winObj.clearInterval,
    requestAnimationFrame: winObj.requestAnimationFrame,
    cancelAnimationFrame: winObj.cancelAnimationFrame,
    MutationObserver: winObj.MutationObserver,
    ResizeObserver: winObj.ResizeObserver,
    CustomEvent: winObj.CustomEvent,
    Image: winObj.Image,
    Audio: winObj.Audio,
    localStorage: winObj.localStorage,
    sessionStorage: winObj.sessionStorage,
    performance: { now: () => 1000 },
  };

  const context = vm.createContext(sandboxGlobals);
  return {
    context,
    win: winObj,
    doc: docObj,
    byId,
    storageMap,
    sessionMap,
    getReloadCount: () => reloadCount,
    getWinListenerCount: (type: string) => winTarget.getListenerCount(type),
    flushRafs: (maxRounds = 4) => {
      for (let round = 0; round < maxRounds && rafs.size > 0; round += 1) {
        const pending = Array.from(rafs.values());
        rafs.clear();
        for (const fn of pending) {
          fn(1000 + (round + 1) * 16);
        }
      }
    },
  };
}

describe('cat-resource-registry & avatar-ui-buttons-base app-shell contracts (1B-C4b)', () => {
  let tempOutDir = '';
  let baseBundleCode = '';
  let petBundleCode = '';
  let chatBundleCode = '';
  let initCode = '';

  beforeAll(async () => {
    const scriptDir = path.dirname(fileURLToPath(import.meta.url));
    const buildScriptUrl = pathToFileURL(
      path.resolve(scriptDir, '../../scripts/build.mjs'),
    ).href;
    const buildMod = (await import(buildScriptUrl)) as unknown as BuildModule;
    tempOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-avatar-c4b-test-'));
    await buildMod.buildAllEntries({ outDir: tempOutDir, logLevel: 'silent' });
    baseBundleCode = fs.readFileSync(path.join(tempOutDir, 'neko-avatar-buttons-base.iife.js'), 'utf8');
    petBundleCode = fs.readFileSync(path.join(tempOutDir, 'neko-pet-shell.iife.js'), 'utf8');
    chatBundleCode = fs.readFileSync(path.join(tempOutDir, 'neko-chat-shell.iife.js'), 'utf8');
    initCode = fs.readFileSync(path.join(tempOutDir, 'init.js'), 'utf8');
  }, 60_000);

  afterAll(() => {
    if (tempOutDir && fs.existsSync(tempOutDir)) {
      fs.rmSync(tempOutDir, { recursive: true, force: true });
    }
  });

  it('declares exact domain names and zero requiredGlobals', () => {
    expect(CAT_RESOURCE_REGISTRY_DOMAIN).toBe('cat-resource-registry');
    expect(CAT_RESOURCE_REGISTRY_REQUIRED_GLOBALS).toEqual([]);
    expect(AVATAR_UI_BUTTONS_BASE_DOMAIN).toBe('avatar-ui-buttons-base');
    expect(AVATAR_UI_BUTTONS_BASE_REQUIRED_GLOBALS).toEqual([]);

    const host: Record<string, unknown> = {};
    const registry = createAppShellRegistry(host);
    registerCatResourceRegistryDomain(registry);
    registerAvatarUiButtonsBaseDomain(registry);

    expect(registry.hasDomain(CAT_RESOURCE_REGISTRY_DOMAIN)).toBe(true);
    expect(registry.hasDomain(AVATAR_UI_BUTTONS_BASE_DOMAIN)).toBe(true);
    expect(registry.isDomainInitialized(CAT_RESOURCE_REGISTRY_DOMAIN)).toBe(false);
    expect(registry.isDomainInitialized(AVATAR_UI_BUTTONS_BASE_DOMAIN)).toBe(false);
  });

  it('neko-avatar-buttons-base.iife.js stays lightweight compared to neko-pet-shell.iife.js', () => {
    expect(baseBundleCode.length).toBeGreaterThan(0);
    expect(petBundleCode.length).toBeGreaterThan(0);
    expect(baseBundleCode.length).toBeLessThan(petBundleCode.length * 0.65);
    expect(baseBundleCode).not.toContain('avatar-ui-buttons-home-extras');
    expect(baseBundleCode).not.toContain('avatar-ui-buttons-desktop-window');
  });

  it('all three built IIFE bundles evaluate on bare window={} with strictly zero side effects', () => {
    const cases: Array<{
      name: string;
      code: string;
      expectedDomains: string[];
      forbiddenDomains: string[];
    }> = [
      {
        name: 'neko-avatar-buttons-base.iife.js',
        code: baseBundleCode,
        expectedDomains: ['cat-resource-registry', 'avatar-ui-buttons-base'],
        forbiddenDomains: [
          'interpage',
          'ui',
          'avatar-ui-buttons-home-extras',
          'avatar-ui-buttons-desktop-window',
        ],
      },
      {
        name: 'neko-chat-shell.iife.js',
        code: chatBundleCode,
        expectedDomains: ['cat-resource-registry', 'interpage', 'ui'],
        forbiddenDomains: [
          'avatar-ui-buttons-base',
          'avatar-ui-buttons-home-extras',
          'avatar-ui-buttons-desktop-window',
        ],
      },
      {
        name: 'neko-pet-shell.iife.js',
        code: petBundleCode,
        expectedDomains: [
          'cat-resource-registry',
          'avatar-ui-buttons-base',
          'avatar-ui-buttons-home-extras',
          'avatar-ui-buttons-desktop-window',
          'interpage',
          'ui',
        ],
        forbiddenDomains: [],
      },
    ];

    for (const tc of cases) {
      const bareWindow: Record<string, unknown> = {};
      const sideEffects: string[] = [];
      const throwingGlobal = (label: string) =>
        new Proxy(
          {},
          {
            get(_t, prop) {
              sideEffects.push(`${label}.${String(prop)}`);
              throw new Error(`Unexpected top-level access to ${label}.${String(prop)} in ${tc.name}`);
            },
          },
        );

      const ctx = vm.createContext({
        window: bareWindow,
        self: bareWindow,
        document: throwingGlobal('document'),
        localStorage: throwingGlobal('localStorage'),
        sessionStorage: throwingGlobal('sessionStorage'),
        console,
      });

      vm.runInContext(tc.code, ctx, { filename: tc.name });

      expect(sideEffects).toEqual([]);
      expect(Object.keys(bareWindow)).toEqual([APP_SHELL_REGISTRY_GLOBAL]);
      expect(bareWindow.NekoCatResourceRegistry).toBeUndefined();
      expect(bareWindow.AvatarButtonMixin).toBeUndefined();

      const registry = bareWindow[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      for (const domain of tc.expectedDomains) {
        expect(registry.hasDomain(domain)).toBe(true);
        expect(registry.isDomainInitialized(domain)).toBe(false);
      }
      for (const domain of tc.forbiddenDomains) {
        expect(registry.hasDomain(domain)).toBe(false);
      }
    }
  });

  it('cat-resource-registry activates idempotently via init.js, resolves groups, and handles group switches', () => {
    const env = createBaseSandbox({ sessionGroup: 'yui_neko' });
    vm.runInContext(chatBundleCode, env.context, { filename: 'neko-chat-shell.iife.js' });

    expect(env.win.NekoCatResourceRegistry).toBeUndefined();
    expect(env.getWinListenerCount('neko:cat-resource-group')).toBe(0);

    env.doc.currentScript = {
      src: 'http://127.0.0.1:48911/static/dist/app-shell/init.js?v=test-1',
      getAttribute: (name: string) => (name === 'data-init-domain' ? 'cat-resource-registry' : null),
    };
    vm.runInContext(initCode, env.context, { filename: 'init.js' });

    const registry = env.win.NekoCatResourceRegistry;
    expect(registry).toBeTruthy();
    expect(registry.selectedAppearanceGroupId).toBe('yui_neko');
    expect(registry.selectedVoiceGroupId).toBe('yui_neko');
    expect(registry.getAppearance('idle.cat1', { random: false }).available).toBe(true);
    expect(registry.getAppearance('idle.cat1', { random: false }).url).toContain('/cat-idle-cat1.webp');
    expect(registry.getVoice('cat1.ambient', { random: false }).available).toBe(true);
    expect(registry.getActionCapabilities('cat1_eat_snack').available).toBe(true);
    expect(registry.getActionCapabilities('does_not_exist')).toEqual({
      available: false,
      reason: 'unknown_action',
    });

    const listenerCountBefore = env.getWinListenerCount('neko:cat-resource-group');
    expect(listenerCountBefore).toBe(1);

    // Re-running init.js must be strictly idempotent (zero duplicate listeners).
    vm.runInContext(initCode, env.context, { filename: 'init.js' });
    expect(env.getWinListenerCount('neko:cat-resource-group')).toBe(1);
    expect(env.win.NekoCatResourceRegistry).toBe(registry);

    // Switching group persists and reloads once.
    env.win.dispatchEvent({
      type: 'neko:cat-resource-group',
      detail: { group: 'dev_neko' },
    });
    expect(env.win.__nekoCatResourceGroup).toBe('dev_neko');
    expect(env.sessionMap.get('neko:cat-resource-group')).toBe('dev_neko');
    expect(env.getReloadCount()).toBe(1);
  });

  it('createNekoCatResourceRegistry falls back to dev_neko on unknown group', () => {
    const mockWin: Record<string, any> = { __nekoCatResourceGroup: 'invalid_group' };
    const api = createNekoCatResourceRegistry(mockWin);
    expect(api.selectedAppearanceGroupId).toBe('dev_neko');
    const eatUrl = api.getAppearance('action.cat1.eat', { random: false }).url ?? '';
    const idleUrl = api.getAppearance('idle.cat1', { random: false }).url ?? '';
    expect(api.getAppearanceDurationMs(eatUrl)).toBeGreaterThan(0);
    expect(api.getAppearanceVisibleInsets(idleUrl)).toBeTruthy();
  });

  it('avatar-ui-buttons-base auto-initializes cat-resource-registry, stays idempotent, and exposes all mixin/window contracts', () => {
    const env = createBaseSandbox();
    vm.runInContext(baseBundleCode, env.context, { filename: 'neko-avatar-buttons-base.iife.js' });

    expect(env.win.NekoCatResourceRegistry).toBeUndefined();
    expect(env.win.AvatarButtonMixin).toBeUndefined();

    env.doc.currentScript = {
      src: 'http://127.0.0.1:48911/static/dist/app-shell/init.js?v=subpage-v2',
      getAttribute: (name: string) => (name === 'data-init-domain' ? 'avatar-ui-buttons-base' : null),
    };
    vm.runInContext(initCode, env.context, { filename: 'init.js' });

    expect(env.win.NekoCatResourceRegistry).toBeTruthy();
    expect(env.win.AvatarButtonMixin).toBeTruthy();
    expect(env.win.nekoIdleCatAudio).toBeTruthy();
    expect(env.win.NekoCatIdlePresentation).toBeTruthy();
    expect(env.win.NekoCatMindActionProviders).toBeTruthy();
    expect(env.win.NekoCatMindYarnObservationAdapter).toBeTruthy();
    expect(env.win.nekoIdleCat1Playground).toBeTruthy();
    expect(typeof env.win._createNekoIdleDragSampleSession).toBe('function');
    expect(typeof env.win._recordNekoIdleDragSample).toBe('function');
    expect(typeof env.win._getNekoIdleDragReleaseVelocity).toBe('function');
    expect(typeof env.win._getActiveNekoIdleReturnTier).toBe('function');

    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(registry.isDomainInitialized('cat-resource-registry')).toBe(true);
    expect(registry.isDomainInitialized('avatar-ui-buttons-base')).toBe(true);

    const catGroupListeners = env.getWinListenerCount('neko:cat-resource-group');
    const actionReqListeners = env.getWinListenerCount('neko:cat-mind:action-request');

    // Re-invoking init.js must not duplicate listeners.
    vm.runInContext(initCode, env.context, { filename: 'init.js' });
    expect(env.getWinListenerCount('neko:cat-resource-group')).toBe(catGroupListeners);
    expect(env.getWinListenerCount('neko:cat-mind:action-request')).toBe(actionReqListeners);

    // Apply mixin and verify all 15 methods plus setup / button / return / cleanup lifecycle.
    class FakeManager {}
    env.win.AvatarButtonMixin.apply(FakeManager.prototype, 'live2d', {});
    const expectedMethods = [
      '_addReturnButtonBreathingAnimation',
      '_setupReturnButtonDrag',
      '_syncButtonStatesWithGlobalState',
      'cleanupFloatingButtons',
      'createButtonElement',
      'createMicMuteButton',
      'createReturnButton',
      'createScreenShareQuickButton',
      'createVoiceSessionQuickControls',
      'getDefaultButtonConfigs',
      'resetAllButtons',
      'setButtonActive',
      'setupFloatingButtonsBase',
      'syncResponsiveButtonVisibility',
      'updateSeparatePopupTriggerIcon',
    ];
    for (const methodName of expectedMethods) {
      expect(typeof (FakeManager.prototype as any)[methodName]).toBe('function');
    }

    const mgr: any = new FakeManager();
    const toolbar = mgr.setupFloatingButtonsBase(null);
    expect(toolbar.id).toBe('live2d-floating-buttons');
    const configs = mgr.getDefaultButtonConfigs();
    expect(configs.length).toBeGreaterThan(0);
    const created = mgr.createButtonElement(configs[0], toolbar, 0);
    expect(created.btn.id).toBe(`live2d-btn-${configs[0].id}`);
    const returnContainer = mgr.createReturnButton();
    expect(returnContainer.id).toBe('live2d-return-button-container');

    // Audio toggle persists cleanly.
    expect(env.win.nekoIdleCatAudio.isEnabled()).toBe(true);
    env.win.nekoIdleCatAudio.setEnabled(false);
    expect(env.win.nekoIdleCatAudio.isEnabled()).toBe(false);
    expect(env.storageMap.get('neko.idleCatAudio.enabled')).toBe('false');

    mgr.cleanupFloatingButtons();
    expect(env.byId.get('live2d-floating-buttons')).toBeUndefined();
  });

  it('readSessionScreenSharing (#4903 C5) supports isScreenSharing(), getState() fallback, and missing sessionControl', () => {
    const runQuickScreenShareProbe = (sessionControl: any) => {
      const env = createBaseSandbox({ sessionControl });
      vm.runInContext(baseBundleCode, env.context, { filename: 'neko-avatar-buttons-base.iife.js' });
      env.doc.currentScript = {
        src: 'http://127.0.0.1:48911/static/dist/app-shell/init.js?v=c5-probe',
        getAttribute: (name: string) => (name === 'data-init-domain' ? 'avatar-ui-buttons-base' : null),
      };
      vm.runInContext(initCode, env.context, { filename: 'init.js' });

      class ProbeManager {}
      env.win.AvatarButtonMixin.apply(ProbeManager.prototype, 'live2d', {});
      const mgr: any = new ProbeManager();
      mgr.setupFloatingButtonsBase(null);
      const wrapper = env.doc.createElement('div');
      const quick = mgr.createScreenShareQuickButton(wrapper);
      const active = quick.button.dataset.active;
      expect(quick.button.getAttribute('aria-pressed')).toBe(active);
      quick.cleanup();
      return active;
    };

    // Primary path: isScreenSharing()
    expect(
      runQuickScreenShareProbe({
        isScreenSharing: () => true,
        subscribeScreenSharing: () => () => {},
      }),
    ).toBe('true');

    // Legacy mock fallback path (required by tests/unit/test_outer_session_control_migration.test.js):
    // provides ONLY getState() + subscribe() without isScreenSharing().
    expect(
      runQuickScreenShareProbe({
        getState: () => ({ screenSharing: true }),
        subscribe: () => () => {},
      }),
    ).toBe('true');

    // Nested screen.active fallback path
    expect(
      runQuickScreenShareProbe({
        getState: () => ({ screen: { active: true } }),
        subscribe: () => () => {},
      }),
    ).toBe('true');

    // Safe degradation when sessionControl is absent
    expect(runQuickScreenShareProbe(undefined)).toBe('false');
  });

  it('NekoCatMindYarnObservationAdapter emits chat_yarn_drag_completed on settled release and suppresses cancelled drags', () => {
    const env = createBaseSandbox();
    vm.runInContext(baseBundleCode, env.context, { filename: 'neko-avatar-buttons-base.iife.js' });
    env.doc.currentScript = {
      src: 'http://127.0.0.1:48911/static/dist/app-shell/init.js?v=yarn-drag-test',
      getAttribute: (name: string) => (name === 'data-init-domain' ? 'avatar-ui-buttons-base' : null),
    };
    vm.runInContext(initCode, env.context, { filename: 'init.js' });

    class FakeManager {}
    env.win.AvatarButtonMixin.apply(FakeManager.prototype, 'live2d', {});
    const manager = new FakeManager() as any;
    const returnContainer = manager.createReturnButton();
    returnContainer.style.display = 'block';
    returnContainer.getBoundingClientRect = () => ({
      left: 100,
      top: 100,
      width: 64,
      height: 64,
      right: 164,
      bottom: 164,
    });
    const returnBtn = env.byId.get('live2d-btn-return');
    expect(returnBtn).toBeTruthy();
    returnBtn.setAttribute('data-neko-idle-tier', 'cat1');

    const observations: any[] = [];
    env.win.addEventListener('neko:cat-mind:observation', (event: any) => {
      if (event?.detail) {
        observations.push(event.detail);
      }
    });

    // Normal drag from far away toward cat1 -> must emit chat_yarn_drag_completed once after RAF settle.
    const startRect = { left: 460, top: 100, width: 48, height: 48 };
    const midRect = { left: 310, top: 100, width: 48, height: 48 };
    const endRect = { left: 190, top: 100, width: 48, height: 48 };
    env.win.dispatchEvent(
      new env.win.CustomEvent('neko:chat-yarn-user-drag', {
        detail: {
          phase: 'start',
          sessionId: 'yarn-normal-1',
          coordinateSpace: 'viewport',
          timestamp: 2000,
          screenRect: startRect,
        },
      }),
    );
    expect(env.win.NekoCatMindYarnObservationAdapter.getGateSnapshot().yarnDragActive).toBe(true);
    env.win.dispatchEvent(
      new env.win.CustomEvent('neko:chat-yarn-user-drag', {
        detail: {
          phase: 'move',
          sessionId: 'yarn-normal-1',
          coordinateSpace: 'viewport',
          timestamp: 2050,
          screenRect: midRect,
        },
      }),
    );
    env.win.dispatchEvent(
      new env.win.CustomEvent('neko:chat-yarn-user-drag', {
        detail: {
          phase: 'end',
          sessionId: 'yarn-normal-1',
          coordinateSpace: 'viewport',
          timestamp: 2100,
          screenRect: endRect,
          moved: true,
        },
      }),
    );
    expect(observations).toHaveLength(0);
    env.flushRafs();
    expect(observations).toHaveLength(1);
    expect(observations[0].type).toBe('chat_yarn_drag_completed');
    expect(observations[0].detail.sessionId).toBe('yarn-normal-1');
    expect(observations[0].detail.endedNearCat).toBe(true);
    expect(env.win.NekoCatMindYarnObservationAdapter.getGateSnapshot()).toEqual({
      yarnDragActive: false,
      yarnSettling: false,
    });

    // Identical geometry cancelled -> must NOT emit chat_yarn_drag_completed.
    env.win.dispatchEvent(
      new env.win.CustomEvent('neko:chat-yarn-user-drag', {
        detail: {
          phase: 'start',
          sessionId: 'yarn-cancel-2',
          coordinateSpace: 'viewport',
          timestamp: 3000,
          screenRect: startRect,
        },
      }),
    );
    env.win.dispatchEvent(
      new env.win.CustomEvent('neko:chat-yarn-user-drag', {
        detail: {
          phase: 'move',
          sessionId: 'yarn-cancel-2',
          coordinateSpace: 'viewport',
          timestamp: 3050,
          screenRect: midRect,
        },
      }),
    );
    env.win.dispatchEvent(
      new env.win.CustomEvent('neko:chat-yarn-user-drag', {
        detail: {
          phase: 'cancel',
          sessionId: 'yarn-cancel-2',
          coordinateSpace: 'viewport',
          timestamp: 3100,
          screenRect: endRect,
          cancelled: true,
        },
      }),
    );
    env.flushRafs();
    expect(observations).toHaveLength(1);
    expect(env.win.NekoCatMindYarnObservationAdapter.getGateSnapshot()).toEqual({
      yarnDragActive: false,
      yarnSettling: false,
    });
  });

  it('neko-pet-shell.iife.js activates exact index.html Slot 1 -> Slot 2 order idempotently with zero test-bridge leakage', () => {
    const env = createBaseSandbox();
    vm.runInContext(petBundleCode, env.context, { filename: 'neko-pet-shell.iife.js' });
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;

    // Exact index.html order: cat-resource-registry -> home-extras -> base -> desktop-window
    expect(() => registry.initDomain('cat-resource-registry')).not.toThrow();
    expect(() => registry.initDomain('avatar-ui-buttons-home-extras')).not.toThrow();
    expect(() => registry.initDomain('avatar-ui-buttons-base')).not.toThrow();
    expect(() => registry.initDomain('avatar-ui-buttons-desktop-window')).not.toThrow();

    expect(registry.isDomainInitialized('cat-resource-registry')).toBe(true);
    expect(registry.isDomainInitialized('avatar-ui-buttons-home-extras')).toBe(true);
    expect(registry.isDomainInitialized('avatar-ui-buttons-base')).toBe(true);
    expect(registry.isDomainInitialized('avatar-ui-buttons-desktop-window')).toBe(true);

    // Production default: test bridge must NOT be attached and internal symbols must NOT leak.
    expect(env.win.__NEKO_AVATAR_BASE_TEST_INTERNALS__).toBeUndefined();
    expect(env.win._playNekoIdleCat1EatAction).toBeUndefined();
    expect(env.win._registerNekoIdleCat1PlaygroundPhysicsBodies).toBeUndefined();
    expect(env.win._nekoIdleCompactSurfaceDragging).toBeUndefined();
  });

  it('opt-in __NEKO_ENABLE_AVATAR_BASE_TEST_BRIDGE__ exposes live internals without polluting window', () => {
    const env = createBaseSandbox();
    env.win.__NEKO_ENABLE_AVATAR_BASE_TEST_BRIDGE__ = true;
    vm.runInContext(baseBundleCode, env.context, { filename: 'neko-avatar-buttons-base.iife.js' });
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    registry.initDomain('avatar-ui-buttons-base');

    const bridge = env.win.__NEKO_AVATAR_BASE_TEST_INTERNALS__;
    expect(bridge).toBeTruthy();
    expect(typeof bridge._playNekoIdleCat1EatAction).toBe('function');
    expect(typeof bridge._registerNekoIdleCat1PlaygroundPhysicsBodies).toBe('function');
    expect(typeof bridge._NEKO_IDLE_CAT1_PLAY_ASSET_URL).toBe('string');
    expect(bridge._NEKO_IDLE_CAT1_PLAY_ASSET_URL.length).toBeGreaterThan(0);

    // Live getter/setter stays synchronized with avatarBaseState & public predicate.
    expect(env.win._isNekoIdleCompactSurfaceDragging()).toBe(false);
    bridge._nekoIdleCompactSurfaceDragging = true;
    expect(bridge.avatarBaseState.compactSurfaceDragging).toBe(true);
    expect(env.win._isNekoIdleCompactSurfaceDragging()).toBe(true);
    bridge._nekoIdleCompactSurfaceDragging = false;
    expect(env.win._isNekoIdleCompactSurfaceDragging()).toBe(false);

    // Bridge itself does not auto-pollute bare globals on window.
    expect(env.win._playNekoIdleCat1EatAction).toBeUndefined();
  });
});
