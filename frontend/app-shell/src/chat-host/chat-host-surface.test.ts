import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import vm from 'node:vm';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { APP_SHELL_REGISTRY_GLOBAL, createAppShellRegistry } from '../runtime-registry';
import { CHAT_HOST_CORE_DOMAIN, initYarnBall } from './index';
import { getChatHostContext } from './context';
import { MINIMIZED_MESSAGE_VIEW_DOMAIN } from './minimized-message-view';
import {
  CHAT_HOST_SURFACE_DOMAIN,
  CHAT_HOST_SURFACE_REQUIRED_GLOBALS,
  createLegacyDesktopShim,
  initGeometryAndMessages,
  initSameWindowHost,
  initChatHostSurfaceDomain,
  registerChatHostSurfaceDomain,
} from './surface';

interface BuildModule {
  buildAllEntries(options?: {
    watch?: boolean;
    outDir?: string;
    logLevel?: string;
  }): Promise<string[]>;
}

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url));
const APP_SHELL_ROOT = path.resolve(THIS_DIR, '..', '..');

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

function createMockElement() {
  const attrs = new Map<string, string>();
  const styleProps = new Map<string, string>();
  return {
    hidden: false,
    isConnected: true,
    classList: createClassList(),
    style: {
      left: '',
      top: '',
      setProperty(k: string, v: string) {
        styleProps.set(k, String(v));
      },
      getPropertyValue(k: string) {
        return styleProps.get(k) || '';
      },
      removeProperty(k: string) {
        styleProps.delete(k);
      },
    },
    dataset: {} as Record<string, string>,
    children: [] as unknown[],
    offsetWidth: 0,
    offsetHeight: 0,
    setAttribute(k: string, v: string) {
      attrs.set(k, String(v));
    },
    getAttribute(k: string) {
      return attrs.has(k) ? attrs.get(k) ?? null : null;
    },
    hasAttribute(k: string) {
      return attrs.has(k);
    },
    removeAttribute(k: string) {
      attrs.delete(k);
    },
    toggleAttribute(k: string, force?: boolean) {
      const next = force === undefined ? !attrs.has(k) : Boolean(force);
      if (next) attrs.set(k, '');
      else attrs.delete(k);
      return next;
    },
    addEventListener() {},
    removeEventListener() {},
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
    appendChild(child: unknown) {
      return child;
    },
    contains() {
      return false;
    },
    matches() {
      return false;
    },
    getBoundingClientRect() {
      return { left: 0, top: 0, width: 320, height: 64, right: 320, bottom: 64, x: 0, y: 0 };
    },
  };
}

function createSurfaceSandbox() {
  const listeners = new Map<string, Array<(e: unknown) => void>>();
  const storage = new Map<string, string>();
  const shell = createMockElement();
  const overlay = createMockElement();
  const root = createMockElement();
  const header = createMockElement();
  const body = createMockElement();
  const docEl = createMockElement();

  const doc = {
    hidden: false,
    body,
    documentElement: docEl,
    currentScript: null as unknown,
    getElementById(id: string) {
      if (id === 'react-chat-window-shell') return shell;
      if (id === 'react-chat-window-overlay') return overlay;
      if (id === 'react-chat-window-root') return root;
      if (id === 'react-chat-window-drag-handle') return header;
      return null;
    },
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
    createElement() {
      return createMockElement();
    },
    addEventListener() {},
    removeEventListener() {},
  };

  const win: Record<string, unknown> = {
    innerWidth: 1280,
    innerHeight: 720,
    location: { pathname: '/chat', search: '', hash: '' },
    document: doc,
    localStorage: {
      getItem(key: string) {
        return storage.has(key) ? storage.get(key) ?? null : null;
      },
      setItem(key: string, value: string) {
        storage.set(key, String(value));
      },
      removeItem(key: string) {
        storage.delete(key);
      },
    },
    addEventListener(type: string, fn: (e: unknown) => void) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type)!.push(fn);
    },
    removeEventListener(type: string, fn: (e: unknown) => void) {
      const list = listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(event: { type: string; detail?: unknown }) {
      const list = listeners.get(event.type) || [];
      for (const fn of list.slice()) fn(event);
      return true;
    },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    requestAnimationFrame: () => 1,
    cancelAnimationFrame: () => {},
    CustomEvent: class CustomEvent {
      type: string;
      detail: unknown;
      constructor(type: string, init?: { detail?: unknown }) {
        this.type = type;
        this.detail = init?.detail;
      }
    },
    Node: function Node() {},
  };
  win.window = win;
  win.self = win;

  const sandbox: Record<string, unknown> = {
    window: win,
    self: win,
    document: doc,
    localStorage: win.localStorage,
    console,
    Math,
    Number,
    String,
    Boolean,
    Object,
    Array,
    Date,
    JSON,
    Set,
    Map,
    Promise,
    RegExp,
    Error,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    CustomEvent: win.CustomEvent,
    Node: win.Node,
    performance: { now: () => 0 },
  };
  sandbox.globalThis = sandbox;
  const context = vm.createContext(sandbox);

  return {
    win,
    doc,
    shell,
    context,
    listenerCount(type: string) {
      return (listeners.get(type) || []).length;
    },
    runInitJs(domain: string) {
      doc.currentScript = {
        dataset: { initDomain: domain },
        getAttribute(name: string) {
          return name === 'data-init-domain' ? domain : null;
        },
      };
      try {
        vm.runInContext(initJsCode, context, { filename: 'init.js' });
      } finally {
        doc.currentScript = null;
      }
    },
  };
}

let tempOutDir = '';
let petBundleCode = '';
let chatBundleCode = '';
let baseBundleCode = '';
let previewBundleCode = '';
let initJsCode = '';

beforeAll(async () => {
  tempOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-app-shell-chat-host-surface-'));
  const buildScriptUrl = pathToFileURL(path.join(APP_SHELL_ROOT, 'scripts', 'build.mjs')).href;
  const buildMod = (await import(buildScriptUrl)) as BuildModule;
  await buildMod.buildAllEntries({ outDir: tempOutDir, logLevel: 'silent' });
  petBundleCode = fs.readFileSync(path.join(tempOutDir, 'neko-pet-shell.iife.js'), 'utf8');
  chatBundleCode = fs.readFileSync(path.join(tempOutDir, 'neko-chat-shell.iife.js'), 'utf8');
  baseBundleCode = fs.readFileSync(path.join(tempOutDir, 'neko-avatar-buttons-base.iife.js'), 'utf8');
  previewBundleCode = fs.readFileSync(path.join(tempOutDir, 'neko-minimized-preview.iife.js'), 'utf8');
  initJsCode = fs.readFileSync(path.join(tempOutDir, 'init.js'), 'utf8');
}, 60_000);

afterAll(() => {
  if (tempOutDir) {
    fs.rmSync(tempOutDir, { recursive: true, force: true });
  }
});

describe('chat-host-surface domain (Track 1B-C3b)', () => {
  it('registers chat-host-surface on pet-shell and chat-shell with zero top-level side effects, and stays absent from base/preview bundles', () => {
    for (const [label, bundleCode] of [
      ['pet-shell', petBundleCode],
      ['chat-shell', chatBundleCode],
    ] as const) {
      const bareWindow: Record<string, unknown> = {};
      bareWindow.window = bareWindow;
      const ctx = vm.createContext({ window: bareWindow, globalThis: bareWindow });
      vm.runInContext(bundleCode, ctx, { filename: `${label}.iife.js` });

      const registry = bareWindow[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(registry.hasDomain(CHAT_HOST_SURFACE_DOMAIN)).toBe(true);
      expect(registry.isDomainInitialized(CHAT_HOST_SURFACE_DOMAIN)).toBe(false);
      expect(bareWindow.__appReactChatWindowParts).toBeUndefined();
      expect(bareWindow.nekoLegacyDesktopShim).toBeUndefined();
    }

    for (const [label, bundleCode] of [
      ['avatar-buttons-base', baseBundleCode],
      ['minimized-preview', previewBundleCode],
    ] as const) {
      const bareWindow: Record<string, unknown> = {};
      bareWindow.window = bareWindow;
      vm.runInContext(bundleCode, vm.createContext({ window: bareWindow, globalThis: bareWindow }), {
        filename: `${label}.iife.js`,
      });
      const registry = bareWindow[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(registry.hasDomain(CHAT_HOST_SURFACE_DOMAIN)).toBe(false);
    }
  });

  it('activates chat-host-surface idempotently via init.js and attaches all 7 surface slice bindings', () => {
    for (const [label, bundleCode] of [
      ['pet-shell', petBundleCode],
      ['chat-shell', chatBundleCode],
    ] as const) {
      const env = createSurfaceSandbox();
      vm.runInContext(bundleCode, env.context, { filename: `${label}.iife.js` });
      env.runInitJs(CHAT_HOST_CORE_DOMAIN);
      env.runInitJs(CHAT_HOST_SURFACE_DOMAIN);

      const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(registry.isDomainInitialized(CHAT_HOST_SURFACE_DOMAIN)).toBe(true);

      expect(env.win.__appReactChatWindowParts).toBeUndefined();
      expect(env.win.nekoLegacyDesktopShim).toBeTruthy();

      const viewShiftCount = env.listenerCount('neko:same-window-chat-view-shift');
      expect(viewShiftCount).toBe(1);
      expect(registry.initDomain(CHAT_HOST_SURFACE_DOMAIN)).toBe(false);
      expect(env.listenerCount('neko:same-window-chat-view-shift')).toBe(viewShiftCount);
    }
  });

  it('registers only the view in the lightweight preview bundle', () => {
    const env = createSurfaceSandbox();
    vm.runInContext(previewBundleCode, env.context, { filename: 'neko-minimized-preview.iife.js' });
    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(registry.listRegisteredDomains()).toEqual([MINIMIZED_MESSAGE_VIEW_DOMAIN]);
    expect(env.win.createNekoMinimizedMessageView).toBeUndefined();
    env.runInitJs(MINIMIZED_MESSAGE_VIEW_DOMAIN);
    expect(typeof env.win.createNekoMinimizedMessageView).toBe('function');
    expect(registry.initDomain(MINIMIZED_MESSAGE_VIEW_DOMAIN)).toBe(false);
    expect(env.win.reactChatWindowHost).toBeUndefined();
    expect(env.win.nekoVisitChat).toBeUndefined();
  });

  it('installs every surface binding in the window-local host context', () => {
    const env = createSurfaceSandbox();
    initYarnBall(env.win);
    initChatHostSurfaceDomain(env.win, env.doc);
    const parts = getChatHostContext(env.win);
    expect(typeof parts.normalizeMessage).toBe('function');
    expect(typeof parts.ensureBundleLoaded).toBe('function');
    expect(typeof parts.setChatSurfaceMode).toBe('function');
    expect(typeof parts.syncMinimizedYarnBall).toBe('function');
    expect(typeof parts.syncMinimizedChatMessage).toBe('function');
    expect(typeof parts.applySameWindowViewShift).toBe('function');
    expect(typeof parts.createLegacyDesktopShim).toBe('function');
    expect(parts.legacyDesktopShim).toBe(env.win.nekoLegacyDesktopShim);
    expect(env.win.__appReactChatWindowParts).toBeUndefined();
    const registry = createAppShellRegistry();
    registerChatHostSurfaceDomain(registry);
    expect(registry.hasDomain(CHAT_HOST_SURFACE_DOMAIN)).toBe(true);
    expect(CHAT_HOST_SURFACE_REQUIRED_GLOBALS).toEqual([]);
  });

  it('preserves baseAvatarUrl contract in geometry-and-messages, zoomFactor clamping in same-window-host, and snapshot no-op in legacy-desktop-shim', () => {
    const env = createSurfaceSandbox();
    const parts: Record<string, any> = {
      state: { messages: [] },
      ensureViewProps: () => ({}),
      normalizeCompactDomRect: (r: unknown) => r,
    };
    getChatHostContext(env.win, parts);
    env.win.appChatAvatar = {
      getCurrentAvatarDataUrl: () => 'data:image/png;base64,LIVE_AVATAR',
    };

    initGeometryAndMessages(env.win, env.doc);
    const normalized = parts.normalizeMessage(
      { id: 'm1', role: 'assistant', text: 'hi', avatarUrl: 'data:image/png;base64,BASE' },
      0,
    );
    expect(normalized.baseAvatarUrl).toBe('data:image/png;base64,BASE');
    expect(normalized.avatarUrl).toBe('data:image/png;base64,LIVE_AVATAR');

    // same-window-host clamps zoomFactor to [0.25, 5]
    env.shell.classList.add('is-minimized');
    env.shell.style.left = '100px';
    env.shell.style.top = '100px';
    parts.getShell = () => env.shell;
    parts.isSameWindowChatHost = () => true;
    initSameWindowHost(env.win, env.doc);
    (env.win.dispatchEvent as (e: unknown) => void)({
      type: 'neko:same-window-chat-view-shift',
      detail: { dx: 50, dy: 25, zoomFactor: 20 },
    });
    expect(env.shell.style.left).toBe('110px');
    expect(env.shell.style.top).toBe('105px');

    // legacy-desktop-shim stays completely inert under snapshot-driven protocol v1
    const shim = createLegacyDesktopShim({
      window: Object.assign({}, env.win, { nekoChatWindow: { setBounds() {} } }),
      document: env.doc,
      parts,
      surfaceProtocol: {
        isSnapshotDriven: () => true,
        supportsWorkAreaClamp: () => true,
      },
    });
    expect(shim.isActive()).toBe(false);
    expect(shim.init()).toBe(false);
    expect(shim.isWorkAreaClampActive()).toBe(false);
  });
});
