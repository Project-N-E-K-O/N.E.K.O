import vm from 'node:vm';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { readBuiltShell, templateScriptSlots } from '../../test/built-shell';
import { CHAT_HOST_FEATURES_DOMAIN, CHAT_HOST_API_DOMAIN } from './interactions';
import { initChatHostCoreDomain } from './index';
import { getChatHostContext } from './context';
import type { AppShellRegistry } from '@neko/shared-contracts';
import {
  CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT,
  VALID_COMPACT_CHAT_STATES,
  VALID_HOST_KINDS,
  VALID_MINIMIZED_IMPLEMENTATIONS,
  VALID_SUPPRESSION_REASONS,
  isSameWindowHostKind,
  isValidMinimizedImplementation,
} from '@neko/shared-contracts/chat-surface-protocol';
import { APP_SHELL_REGISTRY_GLOBAL, createAppShellRegistry } from '../runtime-registry';
import {
  CHAT_HOST_SURFACE_DOMAIN,
} from './surface';
import {
  CHAT_HOST_CORE_DOMAIN,
  CHAT_HOST_CORE_REQUIRED_GLOBALS,
  CHAT_SURFACE_MODES,
  CHAT_SURFACE_MODE_SEQUENCE,
  ELECTRON_COLLAPSED_MAX_SIZE,
  LAUNCH_SOURCE_PRIORITY,
  createChatShellStateMachine,
  createChatSurfaceProtocol,
  initBootstrapShellStateMachine,
  initBootstrapStateAndGeometry,
  initBootstrapSurfaceProtocol,
  registerChatHostCoreDomain,
} from './index';

function createClassList(initial: string[] = []) {
  const set = new Set<string>(initial);
  return {
    add(...names: string[]) {
      names.forEach((n) => set.add(n));
    },
    remove(...names: string[]) {
      names.forEach((n) => set.delete(n));
    },
    toggle(name: string, force?: boolean) {
      if (force === undefined) {
        if (set.has(name)) {
          set.delete(name);
          return false;
        }
        set.add(name);
        return true;
      }
      if (force) {
        set.add(name);
        return true;
      }
      set.delete(name);
      return false;
    },
    contains(name: string) {
      return set.has(name);
    },
  };
}

function createMockElement(overrides: Record<string, unknown> = {}) {
  const attributes = new Map<string, string>();
  const styleProps = new Map<string, string>();
  const styleObj: Record<string, unknown> = {
    setProperty(k: string, v: string) {
      styleProps.set(k, String(v));
    },
    getPropertyValue(k: string) {
      return styleProps.get(k) || '';
    },
    removeProperty(k: string) {
      styleProps.delete(k);
    },
  };
  return Object.assign(
    {
      hidden: false,
      isConnected: true,
      classList: createClassList(),
      style: styleObj,
      dataset: {} as Record<string, string>,
      children: [] as unknown[],
      parentElement: null as unknown,
      offsetParent: {},
      clientWidth: 430,
      clientHeight: 64,
      scrollWidth: 430,
      scrollHeight: 64,
      setAttribute(key: string, value: string) {
        attributes.set(key, String(value));
      },
      getAttribute(key: string) {
        return attributes.has(key) ? attributes.get(key) ?? null : null;
      },
      hasAttribute(key: string) {
        return attributes.has(key);
      },
      toggleAttribute(key: string, force = !attributes.has(key)) {
        if (force) attributes.set(key, '');
        else attributes.delete(key);
        return force;
      },
      removeAttribute(key: string) {
        attributes.delete(key);
      },
      getBoundingClientRect() {
        return { left: 0, top: 0, width: 430, height: 64, right: 430, bottom: 64, x: 0, y: 0 };
      },
      addEventListener() {},
      removeEventListener() {},
      querySelector() {
        return null;
      },
      querySelectorAll() {
        return [];
      },
      contains() {
        return false;
      },
      appendChild(child: Record<string, unknown>) {
        (this.children as unknown[]).push(child);
        child.parentElement = this;
        return child;
      },
      remove() {},
      focus() {},
      blur() {},
    },
    overrides,
  );
}

function createEventTarget() {
  const listeners = new Map<string, Array<(...args: unknown[]) => void>>();
  return {
    addEventListener(type: string, handler: (...args: unknown[]) => void) {
      const list = listeners.get(type) ?? [];
      list.push(handler);
      listeners.set(type, list);
    },
    removeEventListener(type: string, handler: (...args: unknown[]) => void) {
      const list = listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(handler);
      if (idx !== -1) list.splice(idx, 1);
    },
    dispatchEvent(event: { type: string; detail?: unknown }) {
      const list = listeners.get(event.type) ?? [];
      for (const handler of list.slice()) {
        handler(event);
      }
      return true;
    },
    listenerCount(type: string) {
      return (listeners.get(type) ?? []).length;
    },
  };
}

function createChatHostSandbox(options?: {
  bodyClasses?: string[];
  bodyAttributes?: Record<string, string>;
  isElectronPet?: boolean;
  initialFontPreset?: string | null;
  deferReactGlobal?: boolean;
}) {
  const winTarget = createEventTarget();
  const docTarget = createEventTarget();
  const storage = new Map<string, string>();
  if (options?.initialFontPreset) {
    storage.set('neko.reactChatWindow.fontPreset', options.initialFontPreset);
  }
  const localStorage = {
    getItem: (k: string) => (storage.has(k) ? storage.get(k)! : null),
    setItem: (k: string, v: string) => {
      storage.set(k, String(v));
    },
    removeItem: (k: string) => {
      storage.delete(k);
    },
  };

  const elements: Record<string, ReturnType<typeof createMockElement>> = {
    'react-chat-window-overlay': createMockElement({ hidden: false }),
    'react-chat-window-root': createMockElement(),
    'react-chat-window-shell': createMockElement(),
  };

  const docElement = createMockElement();
  const body = createMockElement({ classList: createClassList(options?.bodyClasses ?? []) });
  if (options?.bodyAttributes) {
    for (const [key, value] of Object.entries(options.bodyAttributes)) {
      body.setAttribute(key, value);
    }
  }
  const documentObj: Record<string, unknown> = Object.assign({}, docTarget, {
    readyState: 'loading',
    hidden: false,
    visibilityState: 'visible',
    currentScript: null as unknown,
    body,
    documentElement: docElement,
    getElementById: (id: string) => elements[id] ?? null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: () => createMockElement(),
    createElementNS: () => createMockElement(),
  });

  const quietConsole = { debug() {}, info() {}, log() {}, warn() {}, error() {} };
  const dispatchedCustomEvents: Array<{ type: string; detail?: unknown }> = [];
  let mountedProps: Record<string, unknown> | null = null;

  class MockCustomEvent {
    type: string;
    detail: unknown;
    constructor(type: string, init?: { detail?: unknown }) {
      this.type = type;
      this.detail = init?.detail;
    }
  }
  class MockEvent {
    type: string;
    constructor(type: string) {
      this.type = type;
    }
  }

  const reactStub = {
    mount(_root: unknown, nextProps: Record<string, unknown>) {
      mountedProps = nextProps;
    },
    unmount() {},
  };

  const winObj: Record<string, unknown> = Object.assign({}, winTarget, {
    document: documentObj,
    location: { pathname: '/chat', search: '', hash: '' },
    innerWidth: 1280,
    innerHeight: 720,
    devicePixelRatio: 1,
    localStorage,
    console: quietConsole,
    CustomEvent: MockCustomEvent,
    Event: MockEvent,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    requestAnimationFrame: () => 1,
    cancelAnimationFrame: () => {},
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    getComputedStyle: () => ({ display: 'block', visibility: 'visible' }),
    ...(options?.deferReactGlobal ? {} : { NekoChatWindow: reactStub }),
    dispatchEvent(event: { type: string; detail?: unknown }) {
      dispatchedCustomEvents.push(event);
      return winTarget.dispatchEvent(event);
    },
  });
  if (options?.isElectronPet) {
    winObj.__NEKO_IS_ELECTRON_PET__ = true;
  }
  winObj.window = winObj;
  winObj.self = winObj;

  const sandbox: Record<string, unknown> = {
    window: winObj,
    self: winObj,
    document: documentObj,
    navigator: { userAgent: 'vitest' },
    localStorage,
    console: quietConsole,
    CustomEvent: MockCustomEvent,
    Event: MockEvent,
    Date,
    Math,
    Promise,
    URL,
    URLSearchParams,
    AbortController,
    fetch: async () => ({ ok: false, json: async () => ({}) }),
    getComputedStyle: winObj.getComputedStyle,
    setTimeout: winObj.setTimeout,
    clearTimeout: winObj.clearTimeout,
    setInterval: winObj.setInterval,
    clearInterval: winObj.clearInterval,
    requestAnimationFrame: winObj.requestAnimationFrame,
    cancelAnimationFrame: winObj.cancelAnimationFrame,
  };
  sandbox.globalThis = sandbox;
  const context = vm.createContext(sandbox);

  return {
    context,
    win: winObj,
    doc: documentObj,
    docElement,
    elements,
    storage,
    dispatchedCustomEvents,
    getMountedProps: () => mountedProps,
    installReactStub: () => {
      winObj.NekoChatWindow = reactStub;
    },
    listenerCount: winTarget.listenerCount,
  };
}

describe('chat-host-core domain (Track 1B-C3a)', () => {
  let petBundleCode = '';
  let chatBundleCode = '';
  let baseBundleCode = '';
  let initScriptCode = '';

  beforeAll(() => {
    petBundleCode = readBuiltShell('neko-pet-shell.iife.js');
    chatBundleCode = readBuiltShell('neko-chat-shell.iife.js');
    baseBundleCode = readBuiltShell('neko-avatar-buttons-base.iife.js');
    initScriptCode = readBuiltShell('init.js');
  });

  it('exports exact shared chat-surface-protocol constants and host-kind helpers', () => {
    expect(Object.isFrozen(VALID_MINIMIZED_IMPLEMENTATIONS)).toBe(true);
    expect(VALID_MINIMIZED_IMPLEMENTATIONS).toEqual([
      'same-window-page-ball',
      'native-wayland-self-ball',
      'external-ball-x11-dom-carrier',
      'external-ball-niri-shape-carrier',
      'external-ball-opacity-carrier',
      'external-ball-shape-carrier',
    ]);
    expect(VALID_HOST_KINDS).toEqual(['pet', 'screen', 'game', 'standalone']);
    expect(VALID_SUPPRESSION_REASONS).toEqual([
      'hide-all',
      'user-closed',
      'drawing-guess',
      'auto-show-suppressed',
      'full-selected',
      'cat-playground-ball',
      'storage-gate',
    ]);
    expect(VALID_COMPACT_CHAT_STATES).toEqual(['default', 'options', 'input']);
    expect(isValidMinimizedImplementation('same-window-page-ball')).toBe(true);
    expect(isValidMinimizedImplementation('unknown-carrier')).toBe(false);
    expect(isSameWindowHostKind('pet')).toBe(true);
    expect(isSameWindowHostKind('screen')).toBe(true);
    expect(isSameWindowHostKind('game')).toBe(true);
    expect(isSameWindowHostKind('standalone')).toBe(false);
    expect(isSameWindowHostKind(null)).toBe(false);

    expect(CHAT_HOST_CORE_DOMAIN).toBe('chat-host-core');
    expect(CHAT_HOST_CORE_REQUIRED_GLOBALS).toEqual([]);
    expect(CHAT_SURFACE_MODE_SEQUENCE).toEqual(['compact', 'minimized']);
    expect(CHAT_SURFACE_MODES).toEqual(['full', 'compact', 'minimized']);
    expect(ELECTRON_COLLAPSED_MAX_SIZE).toBe(90);
    expect(LAUNCH_SOURCE_PRIORITY).toEqual({
      auto: 0,
      interpage: 1,
      'nekopower-ask': 2,
      audio: 3,
      theater: 4,
      tutorial: 5,
      user: 6,
    });
  });

  it('evaluates pet-shell and chat-shell bundles with ZERO top-level side effects on bare window = {}', () => {
    for (const [label, bundleCode] of [
      ['neko-pet-shell.iife.js', petBundleCode],
      ['neko-chat-shell.iife.js', chatBundleCode],
    ] as const) {
      const bareWindow: Record<string, unknown> = {};
      bareWindow.window = bareWindow;
      const ctx = vm.createContext({ window: bareWindow, globalThis: bareWindow });
      vm.runInContext(bundleCode, ctx, { filename: label });

      const keys = Object.keys(bareWindow).filter((k) => k !== 'window').sort();
      expect(keys, `${label} leaked globals during bare evaluation`).toEqual([APP_SHELL_REGISTRY_GLOBAL]);

      const registry = bareWindow[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(registry.hasDomain(CHAT_HOST_CORE_DOMAIN)).toBe(true);
      expect(registry.isDomainInitialized(CHAT_HOST_CORE_DOMAIN)).toBe(false);
      expect(bareWindow.NekoYarnBall).toBeUndefined();
      expect(bareWindow.nekoChatSurfaceProtocol).toBeUndefined();
      expect(bareWindow.__appReactChatWindowParts).toBeUndefined();
      expect(bareWindow.nekoStandaloneWindowAdapter).toBeUndefined();
      expect(bareWindow.nekoGameLeaseBridge).toBeUndefined();
    }

    // Lightweight subpage bundle must NOT include chat-host-core.
    const baseWindow: Record<string, unknown> = {};
    baseWindow.window = baseWindow;
    vm.runInContext(baseBundleCode, vm.createContext({ window: baseWindow, globalThis: baseWindow }), {
      filename: 'neko-avatar-buttons-base.iife.js',
    });
    const baseRegistry = baseWindow[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(baseRegistry.hasDomain(CHAT_HOST_CORE_DOMAIN)).toBe(false);
  });

  it('initializes chat-host-core idempotently via init.js data-init-domain on both pet-shell and chat-shell', () => {
    for (const [label, bundleCode] of [
      ['neko-pet-shell.iife.js', petBundleCode],
      ['neko-chat-shell.iife.js', chatBundleCode],
    ] as const) {
      const env = createChatHostSandbox({ initialFontPreset: 'system' });
      vm.runInContext(bundleCode, env.context, { filename: label });

      // Simulate `<script src="/static/dist/app-shell/init.js" data-init-domain="chat-host-core"></script>`
      env.doc.currentScript = {
        getAttribute: (name: string) => (name === 'data-init-domain' ? CHAT_HOST_CORE_DOMAIN : null),
      };
      vm.runInContext(initScriptCode, env.context, { filename: 'init.js' });

      const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(registry.isDomainInitialized(CHAT_HOST_CORE_DOMAIN)).toBe(true);

      const yarnBall = env.win.NekoYarnBall as Record<string, unknown>;
      const protocol = env.win.nekoChatSurfaceProtocol as Record<string, unknown>;
      const adapter = env.win.nekoStandaloneWindowAdapter as Record<string, unknown>;
      const leaseBridge = env.win.nekoGameLeaseBridge as Record<string, unknown>;
      expect(env.win.__appReactChatWindowParts).toBeUndefined();

      expect(yarnBall).toBeTruthy();
      expect(typeof yarnBall.buildTail).toBe('function');
      expect(typeof yarnBall.smoothPath).toBe('function');
      expect(protocol).toBeTruthy();
      expect(typeof protocol.connect).toBe('function');
      expect(adapter).toBeTruthy();
      expect(typeof adapter.init).toBe('function');
      expect(leaseBridge).toBeTruthy();
      expect(typeof leaseBridge.init).toBe('function');

      // Re-invoking initDomain('chat-host-core') is strictly idempotent.
      const beforeFontListeners = env.listenerCount('neko:chat-font-preset-changed');
      const secondResult = registry.initDomain(CHAT_HOST_CORE_DOMAIN);
      expect(secondResult).toBe(false);
      expect(env.win.NekoYarnBall).toBe(yarnBall);
      expect(env.win.nekoChatSurfaceProtocol).toBe(protocol);
      expect(env.win.nekoStandaloneWindowAdapter).toBe(adapter);
      expect(env.win.nekoGameLeaseBridge).toBe(leaseBridge);
      expect(env.listenerCount('neko:chat-font-preset-changed')).toBe(beforeFontListeners);
    }
  });

  it('shares the core context within one window and isolates other hosts', () => {
    const first = createChatHostSandbox();
    const second = createChatHostSandbox();
    try {
      vi.stubGlobal('window', first.win);
      vi.stubGlobal('document', first.doc);
      vi.stubGlobal('localStorage', first.win.localStorage);
      const parts = initChatHostCoreDomain();
      expect(getChatHostContext(first.win)).toBe(parts);
      expect(first.win.__appReactChatWindowParts).toBeUndefined();
      expect(parts.shellStateMachine).toBeTruthy();
      expect(typeof parts.createChatWindowLaunchCoordinator).toBe('function');
      expect(parts.state).toBeTruthy();
      expect(parts.standaloneWindowAdapter).toBe(first.win.nekoStandaloneWindowAdapter);
      expect(parts.gameLeaseBridge).toBe(first.win.nekoGameLeaseBridge);
      expect(getChatHostContext(second.win)).not.toBe(parts);
      expect(getChatHostContext(second.win).state).toBeUndefined();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each(['chat-shell', 'pet-shell'])('activates %s in template order and installs one host', (entry) => {
    const template = entry === 'chat-shell' ? 'chat.html' : 'index.html';
    const required = [
      '/static/game/system/game-audio-system.js', CHAT_HOST_CORE_DOMAIN,
      '/static/react/neko-chat/neko-chat-window.iife.js', CHAT_HOST_SURFACE_DOMAIN, CHAT_HOST_FEATURES_DOMAIN,
      'visit-persona-panel', CHAT_HOST_API_DOMAIN,
    ];
    expect(templateScriptSlots(template).filter(slot => required.includes(slot))).toEqual(required);
    const env = createChatHostSandbox({ deferReactGlobal: true });
    expect(env.win.NekoChatWindow).toBeUndefined();
    const code = entry === 'chat-shell' ? chatBundleCode : petBundleCode;
    vm.runInContext(code, env.context, { filename: entry });
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(registry.initDomain(CHAT_HOST_CORE_DOMAIN)).toBe(true);
    expect(env.win.NekoChatWindow).toBeUndefined();
    // Match templates/chat.html and templates/index.html load order:
    // React IIFE mounts NekoChatWindow after chat-host-core and before chat-host-surface.
    env.installReactStub();
    expect(registry.initDomain(CHAT_HOST_SURFACE_DOMAIN)).toBe(true);

    const adapterRef = env.win.nekoStandaloneWindowAdapter;
    const leaseBridgeRef = env.win.nekoGameLeaseBridge;
    expect(env.win.nekoVisitChat).toBeUndefined();
    expect(registry.initDomain(CHAT_HOST_FEATURES_DOMAIN)).toBe(true);
    expect(env.win.__appReactChatWindowParts).toBeUndefined();
    expect(typeof env.win.createNekoMinimizedMessageView).toBe('function');
    expect(env.win.nekoCatLocalChatLexicon).toBeTruthy();
    expect(env.win.nekoCatLocalChatManager).toBeTruthy();
    expect(env.win.nekoVisitChat).toBeTruthy();
    const visit = env.win.nekoVisitChat;
    expect((env.win.reactChatWindowHost as Record<string, unknown>).openWindow).toBeUndefined();
    expect(registry.initDomain(CHAT_HOST_API_DOMAIN)).toBe(true);
    expect(registry.initDomain(CHAT_HOST_FEATURES_DOMAIN)).toBe(false);
    expect(registry.initDomain(CHAT_HOST_API_DOMAIN)).toBe(false);
    expect(env.win.nekoVisitChat).toBe(visit);
    expect(env.win.nekoStandaloneWindowAdapter).toBe(adapterRef);
    expect(env.win.nekoGameLeaseBridge).toBe(leaseBridgeRef);
    expect(env.win.nekoLegacyDesktopShim).toBeTruthy();
    expect(env.win.__appReactChatWindowParts).toBeUndefined();
    const host = env.win.reactChatWindowHost as Record<string, unknown>;
    expect(host).toBeTruthy();
    expect(typeof host.openWindow).toBe('function');
    expect(typeof host.closeWindow).toBe('function');
    expect(typeof host.setChatSurfaceMode).toBe('function');
    expect(typeof host.setViewProps).toBe('function');
    expect(typeof host.appendMessage).toBe('function');

    // Exercise live React host render props end-to-end.
    (host.setViewProps as (p: Record<string, unknown>) => void)({});
    expect(env.getMountedProps()).toBeTruthy();
  });

  it.each(['window-blur', 'buttons-release'])('ends a web compact drag without mouseup on %s', reason => {
    const env = createChatHostSandbox({ bodyAttributes: { 'data-initial-chat-surface-mode': 'compact' } });
    env.elements['react-chat-window-drag-handle'] = createMockElement();
    env.doc.readyState = 'complete';
    vm.runInContext(petBundleCode, env.context);
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    for (const domain of [CHAT_HOST_CORE_DOMAIN, CHAT_HOST_SURFACE_DOMAIN, CHAT_HOST_FEATURES_DOMAIN, CHAT_HOST_API_DOMAIN]) {
      registry.initDomain(domain);
    }
    const shell = env.elements['react-chat-window-shell'];
    const dispatch = env.win.dispatchEvent as (e: { type: string; detail: unknown }) => void;
    dispatch({ type: 'neko:compact-surface-drag-grab', detail: { clientX: 27, clientY: 127 } });
    expect(shell.classList.contains('is-dragging')).toBe(true);
    dispatch({ type: 'neko:compact-surface-drag-end', detail: { reason } });
    expect(shell.classList.contains('is-dragging')).toBe(false);
  });

  it('rejects protocolVersion !== 1 snapshots on non-Pet hosts without advancing lastSeenSeq', () => {
    const env = createChatHostSandbox({
      bodyClasses: ['electron-chat-window'],
      isElectronPet: false,
    });
    vm.runInContext(chatBundleCode, env.context, { filename: 'neko-chat-shell.iife.js' });
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    registry.initDomain(CHAT_HOST_CORE_DOMAIN);

    const protocol = env.win.nekoChatSurfaceProtocol as {
      ingestSnapshot: (snap: Record<string, unknown>) => { applied: boolean; reason?: string };
      getStatus: () => { lastSeenSeq: number };
    };
    const badResult = protocol.ingestSnapshot({
      protocolVersion: 2,
      seq: 10,
      epoch: 1,
      hostSession: 's1',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      minimizedImplementation: 'same-window-page-ball',
      hostKind: 'standalone',
    });
    expect(badResult.applied).toBe(false);
    expect(badResult.reason).toBe('invalid-snapshot');
    expect(protocol.getStatus().lastSeenSeq).toBe(-1);

    const goodResult = protocol.ingestSnapshot({
      protocolVersion: 1,
      seq: 11,
      epoch: 1,
      hostSession: 's1',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      minimizedImplementation: 'same-window-page-ball',
      hostKind: 'standalone',
    });
    expect(goodResult.applied).toBe(true);
    expect(protocol.getStatus().lastSeenSeq).toBe(11);
  });

  it('ignores snapshots and prevents Electron Pet host from activating standalone-window-adapter', () => {
    const env = createChatHostSandbox({ isElectronPet: true });
    vm.runInContext(petBundleCode, env.context, { filename: 'neko-pet-shell.iife.js' });
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    registry.initDomain(CHAT_HOST_CORE_DOMAIN);

    const protocol = env.win.nekoChatSurfaceProtocol as {
      ingestSnapshot: (snap: Record<string, unknown>) => { applied: boolean; reason?: string };
      getStatus: () => { lastSeenSeq: number };
    };
    const petResult = protocol.ingestSnapshot({
      protocolVersion: 1,
      seq: 10,
      epoch: 1,
      hostSession: 's1',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      minimizedImplementation: 'same-window-page-ball',
      hostKind: 'pet',
    });
    expect(petResult.applied).toBe(false);
    expect(petResult.reason).toBe('pet-host-ignored');
    expect(protocol.getStatus().lastSeenSeq).toBe(-1);

    const adapter = env.win.nekoStandaloneWindowAdapter as { init: () => boolean };
    expect(adapter.init()).toBe(false);
    expect(Object.prototype.hasOwnProperty.call(env.win, '__nekoChatMinH')).toBe(false);
  });

  it('registers chat-host-core onto a standalone AppShellRegistry instance without touching globals', () => {
    const registry = createAppShellRegistry();
    registerChatHostCoreDomain(registry);
    expect(registry.hasDomain(CHAT_HOST_CORE_DOMAIN)).toBe(true);
    expect(registry.isDomainInitialized(CHAT_HOST_CORE_DOMAIN)).toBe(false);
    expect(registry.listRegisteredDomains()).toEqual([CHAT_HOST_CORE_DOMAIN]);
  });

  it('normalizes numeric-string seq to number across ingest, machine events, and machine readback', () => {
    const env = createChatHostSandbox({
      bodyClasses: ['electron-chat-window'],
      isElectronPet: false,
    });
    const parts: Record<string, unknown> = {};
    const machine = createChatShellStateMachine({ window: env.win, parts });
    const protocol = createChatSurfaceProtocol({
      window: env.win,
      parts,
      shellStateMachine: machine,
    });

    const ingestRes = protocol.ingestSnapshot({
      protocolVersion: 1,
      seq: '2' as unknown as number,
      epoch: 1,
      hostSession: 's-norm',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      minimizedImplementation: 'same-window-page-ball',
      hostKind: 'standalone',
    });
    expect(ingestRes.applied).toBe(true);
    expect(typeof ingestRes.snapshot?.seq).toBe('number');
    expect(ingestRes.snapshot?.seq).toBe(2);
    expect(typeof protocol.getLatestSnapshot()?.seq).toBe('number');
    expect(protocol.getLatestSnapshot()?.seq).toBe(2);

    // State-machine event path (direct machine apply -> protocol subscriber).
    machine.applyAuthoritativeSnapshot({
      protocolVersion: 1,
      seq: '3',
      epoch: 1,
      hostSession: 's-norm',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      minimizedImplementation: 'same-window-page-ball',
      hostKind: 'standalone',
    });
    expect(typeof protocol.getLatestSnapshot()?.seq).toBe('number');
    expect(protocol.getLatestSnapshot()?.seq).toBe(3);

    // State-machine readback path (fresh protocol syncing from an existing machine).
    const readbackMachine = createChatShellStateMachine({ window: env.win, parts: {} });
    readbackMachine.applyAuthoritativeSnapshot({
      protocolVersion: 1,
      seq: '7',
      epoch: 2,
      hostSession: 's-norm-2',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      minimizedImplementation: 'same-window-page-ball',
      hostKind: 'standalone',
    });
    const readbackProtocol = createChatSurfaceProtocol({
      window: env.win,
      parts: {},
      shellStateMachine: readbackMachine,
    });
    readbackProtocol.connect();
    expect(typeof readbackProtocol.getLatestSnapshot()?.seq).toBe('number');
    expect(readbackProtocol.getLatestSnapshot()?.seq).toBe(7);
    protocol.destroy();
    readbackProtocol.destroy();
  });

  it('normalizes empty and boolean command replies at dispatchCommand and requestInitialSnapshotIfMissing boundary', async () => {
    const env = createChatHostSandbox({
      bodyClasses: ['electron-chat-window'],
      isElectronPet: false,
    });
    let nextReply: unknown = undefined;
    const protocol = createChatSurfaceProtocol({
      window: env.win,
      parts: {},
      getDesktopChatSurface: () => ({
        protocolVersion: 1,
        supportsSurfaceSnapshot: true,
        getCapabilities: () => ({ protocolVersion: 1, supportsSurfaceSnapshot: true }),
        dispatchCommand: () => nextReply,
      }),
    });

    // undefined -> non-null ChatSurfaceCommandResult with accepted: false
    nextReply = undefined;
    const emptyReply = await protocol.dispatchCommand({ kind: 'ping' });
    expect(emptyReply).toEqual({
      accepted: false,
      reason: 'empty-command-reply',
      snapshot: null,
    });

    // requestInitialSnapshotIfMissing remote branch inherits non-null boundary
    const initialEmpty = await protocol.requestInitialSnapshotIfMissing();
    expect(initialEmpty.accepted).toBe(false);
    expect(initialEmpty.reason).toBe('empty-command-reply');

    // legacy boolean true -> { accepted: true, snapshot }
    nextReply = true;
    const legacyTrue = await protocol.dispatchCommand({ kind: 'report-viewport-committed' });
    expect(legacyTrue.accepted).toBe(true);

    // boolean false -> { accepted: false, reason: 'command-rejected', snapshot }
    nextReply = false;
    const legacyFalse = await protocol.dispatchCommand({ kind: 'report-viewport-committed' });
    expect(legacyFalse.accepted).toBe(false);
    expect(legacyFalse.reason).toBe('command-rejected');

    // object replies keep all existing fields verbatim
    nextReply = { accepted: true, customToken: 'keep-me' };
    const objectReply = await protocol.dispatchCommand({ kind: 'custom' });
    expect(objectReply).toEqual({ accepted: true, customToken: 'keep-me' });
    protocol.destroy();
  });

  it('reuses the per-window protocol instance on repeated initBootstrapSurfaceProtocol calls and leaves zero listeners after destroy', () => {
    const env = createChatHostSandbox({
      bodyClasses: ['electron-chat-window'],
      isElectronPet: false,
    });
    const first = initBootstrapSurfaceProtocol(env.win);
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    expect(env.win.__appReactChatWindowParts).toBeUndefined();
    const second = initBootstrapSurfaceProtocol(env.win);
    expect(second).toBe(first);
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    second.destroy();
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(0);

    // Subsequent snapshot DOM events must NOT be processed by any orphaned listener.
    const CustomEventCtor = env.win.CustomEvent as new (
      type: string,
      init?: { detail?: unknown },
    ) => { type: string; detail?: unknown };
    (env.win.dispatchEvent as (evt: { type: string; detail?: unknown }) => void)(
      new CustomEventCtor(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT, {
        detail: {
          protocolVersion: 1,
          seq: 99,
          epoch: 1,
          hostSession: 's-after-destroy',
          visible: true,
          renderActive: true,
          surfaceMode: 'compact',
          minimizedImplementation: 'same-window-page-ball',
          hostKind: 'standalone',
        },
      }),
    );
    expect(first.getStatus().lastSeenSeq).toBe(-1);
  });

  it('reuses the per-window state machine on repeated initBootstrapShellStateMachine calls without duplicating DOM snapshot bridges', () => {
    const env = createChatHostSandbox({
      bodyClasses: ['electron-chat-window'],
      isElectronPet: false,
    });
    const first = initBootstrapShellStateMachine(env.win);
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    let notifications = 0;
    first.subscribe(() => {
      notifications += 1;
    });

    expect(env.win.__appReactChatWindowParts).toBeUndefined();
    const second = initBootstrapShellStateMachine(env.win);
    expect(second).toBe(first);
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    const CustomEventCtor = env.win.CustomEvent as new (
      type: string,
      init?: { detail?: unknown },
    ) => { type: string; detail?: unknown };
    (env.win.dispatchEvent as (evt: { type: string; detail?: unknown }) => void)(
      new CustomEventCtor(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT, {
        detail: {
          protocolVersion: 1,
          seq: 5,
          epoch: 1,
          hostSession: 's-sm',
          visible: true,
          renderActive: true,
          surfaceMode: 'compact',
          minimizedImplementation: 'same-window-page-ball',
          hostKind: 'standalone',
        },
      }),
    );
    expect(notifications).toBe(1);
    expect(first.getState().lastSnapshotSeq).toBe(5);
  });

  it('prevents a replaced protocol instance from re-attaching listeners via connect(), while still allowing standalone reconnect after destroy()', async () => {
    const env = createChatHostSandbox({
      bodyClasses: ['electron-chat-window'],
      isElectronPet: false,
    });
    const first = initBootstrapSurfaceProtocol(env.win);
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    // Standalone destroy -> reconnect without replacement still works.
    first.destroy();
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(0);
    await first.connect();
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    // Destroy A then init B replaces A; stale A.connect() must NOT re-attach a second listener.
    first.destroy();
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(0);
    const second = initBootstrapSurfaceProtocol(env.win);
    expect(second).not.toBe(first);
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    await first.connect();
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    // An independent standalone protocol created directly on the same window is NOT superseded.
    const standalone = createChatSurfaceProtocol({ window: env.win, parts: {} });
    await standalone.connect();
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(2);
    standalone.destroy();
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    second.destroy();
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(0);

    const CustomEventCtor = env.win.CustomEvent as new (
      type: string,
      init?: { detail?: unknown },
    ) => { type: string; detail?: unknown };
    (env.win.dispatchEvent as (evt: { type: string; detail?: unknown }) => void)(
      new CustomEventCtor(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT, {
        detail: {
          protocolVersion: 1,
          seq: 101,
          epoch: 1,
          hostSession: 's-replaced',
          visible: true,
          renderActive: true,
          surfaceMode: 'compact',
          minimizedImplementation: 'same-window-page-ball',
          hostKind: 'standalone',
        },
      }),
    );
    expect(first.getStatus().lastSeenSeq).toBe(-1);
    expect(second.getStatus().lastSeenSeq).toBe(-1);
  });

  it('rebinds a reused protocol instance to the new parts bag so buffered snapshots flush into the new state machine on connect()', async () => {
    const env = createChatHostSandbox({
      bodyClasses: ['electron-chat-window'],
      isElectronPet: false,
    });
    const first = initBootstrapSurfaceProtocol(env.win);
    const buffered = first.ingestSnapshot({
      protocolVersion: 1,
      seq: 1,
      epoch: 1,
      hostSession: 's-rebind-proto',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      minimizedImplementation: 'same-window-page-ball',
      hostKind: 'standalone',
    });
    expect(buffered.applied).toBe(true);
    expect(first.getLatestSnapshot()?.seq).toBe(1);

    expect(env.win.__appReactChatWindowParts).toBeUndefined();
    const reused = initBootstrapSurfaceProtocol(env.win);
    expect(reused).toBe(first);
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    const machine = initBootstrapShellStateMachine(env.win);
    expect(env.win.__appReactChatWindowParts).toBeUndefined();
    await reused.connect();

    expect(reused.getLatestSnapshot()?.seq).toBe(1);
    expect(machine.getState().lastSnapshotSeq).toBe(1);
    reused.destroy();
  });

  it('rebinds a reused state machine to the per-window context so compact Electron hosts still coerce full -> compact', () => {
    const env = createChatHostSandbox({
      bodyClasses: ['electron-chat-window'],
      bodyAttributes: { 'data-chat-host-kind': 'compact' },
      isElectronPet: false,
    });
    const first = initBootstrapShellStateMachine(env.win);
    let notifications = 0;
    first.subscribe(() => {
      notifications += 1;
    });

    expect(env.win.__appReactChatWindowParts).toBeUndefined();
    const second = initBootstrapShellStateMachine(env.win);
    expect(second).toBe(first);
    expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);

    const prevDoc = (globalThis as Record<string, unknown>).document;
    const prevWin = (globalThis as Record<string, unknown>).window;
    const prevLocalStorage = (globalThis as Record<string, unknown>).localStorage;
    try {
      (globalThis as Record<string, unknown>).document = env.doc;
      (globalThis as Record<string, unknown>).window = env.win;
      (globalThis as Record<string, unknown>).localStorage = env.win.localStorage;
      initBootstrapStateAndGeometry();

      expect(env.win.__appReactChatWindowParts).toBeUndefined();
      const result = second.requestSurfaceMode('full', { source: 'test-rebind-compact-host' });
      expect(result.mode).toBe('compact');
      expect(second.getSurfaceMode()).toBe('compact');
      expect(second.getState().surfaceMode).toBe('compact');

      // Re-init after state-and-geometry was already installed must still preserve coercion via fallback.
      const third = initBootstrapShellStateMachine(env.win);
      expect(third).toBe(first);
      expect(env.listenerCount(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT)).toBe(1);
      expect(third.requestSurfaceMode('full', { source: 'test-rebind-preserve-coerce' }).mode).toBe(
        'compact',
      );

      // Existing subscriber registered on `first` must still fire exactly once per DOM snapshot.
      const beforeNotifications = notifications;
      const CustomEventCtor = env.win.CustomEvent as new (
        type: string,
        init?: { detail?: unknown },
      ) => { type: string; detail?: unknown };
      (env.win.dispatchEvent as (evt: { type: string; detail?: unknown }) => void)(
        new CustomEventCtor(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT, {
          detail: {
            protocolVersion: 1,
            seq: 12,
            epoch: 1,
            hostSession: 's-rebind-sm',
            visible: true,
            renderActive: true,
            surfaceMode: 'compact',
            minimizedImplementation: 'same-window-page-ball',
            hostKind: 'compact',
          },
        }),
      );
      expect(notifications).toBe(beforeNotifications + 1);
      expect(first.getState().lastSnapshotSeq).toBe(12);
    } finally {
      if (prevDoc === undefined) delete (globalThis as Record<string, unknown>).document;
      else (globalThis as Record<string, unknown>).document = prevDoc;
      if (prevWin === undefined) delete (globalThis as Record<string, unknown>).window;
      else (globalThis as Record<string, unknown>).window = prevWin;
      if (prevLocalStorage === undefined) delete (globalThis as Record<string, unknown>).localStorage;
      else (globalThis as Record<string, unknown>).localStorage = prevLocalStorage;
    }
  });
});
