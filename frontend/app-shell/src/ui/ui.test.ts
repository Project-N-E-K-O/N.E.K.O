import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import vm from 'node:vm';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { APP_SHELL_REGISTRY_GLOBAL, createAppShellRegistry } from '../runtime-registry';
import {
  UI_DOMAIN,
  UI_REQUIRED_GLOBALS,
  registerUiDomain,
} from './wrapup-final-guards';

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

interface FakeElement extends EventTargetLike {
  id: string;
  tagName: string;
  isConnected: boolean;
  className: string;
  textContent: string;
  innerHTML: string;
  dataset: Record<string, string>;
  style: Record<string, unknown> & {
    setProperty: (prop: string, val: string, priority?: string) => void;
    getPropertyValue: (prop: string) => string;
    removeProperty: (prop: string) => void;
  };
  classList: {
    add: (...tokens: string[]) => void;
    remove: (...tokens: string[]) => void;
    toggle: (token: string, force?: boolean) => boolean;
    contains: (token: string) => boolean;
  };
  attributes: Map<string, string>;
  children: FakeElement[];
  childNodes: FakeElement[];
  parentNode: FakeElement | null;
  offsetWidth: number;
  offsetHeight: number;
  matches: (selector: string) => boolean;
  blur: () => void;
  setAttribute: (name: string, value: string) => void;
  getAttribute: (name: string) => string | null;
  removeAttribute: (name: string) => void;
  hasAttribute: (name: string) => boolean;
  appendChild: (child: FakeElement) => FakeElement;
  removeChild: (child: FakeElement) => FakeElement;
  remove: () => void;
  querySelector: (selector: string) => FakeElement | null;
  querySelectorAll: (selector: string) => FakeElement[];
  getBoundingClientRect: () => {
    left: number;
    top: number;
    right: number;
    bottom: number;
    width: number;
    height: number;
  };
  click: () => void;
}

function createFakeElement(tagName = 'div', id = ''): FakeElement {
  const classes = new Set<string>();
  const attrs = new Map<string, string>();
  const styleProps = new Map<string, string>();
  const children: FakeElement[] = [];

  const styleTarget: Record<string, unknown> = {
    setProperty(prop: string, val: string) {
      styleProps.set(prop, String(val));
      styleTarget[prop] = String(val);
    },
    getPropertyValue(prop: string) {
      return styleProps.get(prop) ?? (typeof styleTarget[prop] === 'string' ? String(styleTarget[prop]) : '');
    },
    removeProperty(prop: string) {
      styleProps.delete(prop);
      delete styleTarget[prop];
    },
  };

  const el: FakeElement = Object.assign(createEventTarget(), {
    id,
    tagName: tagName.toUpperCase(),
    isConnected: true,
    className: '',
    textContent: '',
    innerHTML: '',
    dataset: {} as Record<string, string>,
    style: styleTarget as FakeElement['style'],
    classList: {
      add(...tokens: string[]) {
        for (const t of tokens) classes.add(t);
      },
      remove(...tokens: string[]) {
        for (const t of tokens) classes.delete(t);
      },
      toggle(token: string, force?: boolean) {
        if (force === true) {
          classes.add(token);
          return true;
        }
        if (force === false) {
          classes.delete(token);
          return false;
        }
        if (classes.has(token)) {
          classes.delete(token);
          return false;
        }
        classes.add(token);
        return true;
      },
      contains(token: string) {
        return classes.has(token);
      },
    },
    attributes: attrs,
    children,
    childNodes: children,
    parentNode: null as FakeElement | null,
    offsetWidth: 100,
    offsetHeight: 100,
    matches: () => false,
    blur: () => {},
    setAttribute(name: string, value: string) {
      attrs.set(name, String(value));
    },
    getAttribute(name: string) {
      return attrs.has(name) ? attrs.get(name)! : null;
    },
    removeAttribute(name: string) {
      attrs.delete(name);
    },
    hasAttribute(name: string) {
      return attrs.has(name);
    },
    appendChild(child: FakeElement) {
      child.parentNode = el;
      child.isConnected = true;
      children.push(child);
      return child;
    },
    removeChild(child: FakeElement) {
      const idx = children.indexOf(child);
      if (idx !== -1) children.splice(idx, 1);
      child.parentNode = null;
      return child;
    },
    remove() {
      if (el.parentNode) {
        el.parentNode.removeChild(el);
      }
    },
    querySelector(selector: string) {
      return el.querySelectorAll(selector)[0] ?? null;
    },
    querySelectorAll(selector: string) {
      const out: FakeElement[] = [];
      const walk = (node: FakeElement) => {
        for (const child of node.children) {
          if (matchesSimpleSelector(child, selector)) {
            out.push(child);
          }
          walk(child);
        }
      };
      walk(el);
      return out;
    },
    getBoundingClientRect() {
      return { left: 10, top: 20, right: 110, bottom: 120, width: 100, height: 100 };
    },
    click() {
      el.dispatchEvent({ type: 'click' });
    },
  });
  return el;
}

function matchesSimpleSelector(el: FakeElement, selector: string): boolean {
  if (selector.startsWith('#')) {
    return el.id === selector.slice(1);
  }
  if (selector.startsWith('.')) {
    const cls = selector.slice(1);
    return el.classList.contains(cls) || el.className.split(/\s+/).includes(cls);
  }
  const prefixMatch = selector.match(/^\[id\^="([^"]+)"\]$/);
  if (prefixMatch) {
    return el.id.startsWith(prefixMatch[1]);
  }
  const suffixMatch = selector.match(/^\[id\$="([^"]+)"\]$/);
  if (suffixMatch) {
    return el.id.endsWith(suffixMatch[1]);
  }
  if (selector === 'canvas') {
    return el.tagName === 'CANVAS';
  }
  return false;
}

function createUiSandbox(options?: {
  pathname?: string;
  omitGlobals?: ReadonlyArray<string>;
  elementsById?: Record<string, FakeElement>;
  pointerGate?: Record<string, unknown>;
  emptyShell?: boolean;
}) {
  const pathname = options?.pathname ?? '/';
  const omit = new Set(options?.omitGlobals ?? []);
  const elementsById = new Map<string, FakeElement>(
    Object.entries(options?.elementsById ?? {}),
  );

  let nextTimerId = 1;
  const activeTimers = new Map<number, { fn: () => void; delayMs: number }>();

  class FakeCustomEvent {
    type: string;
    detail: unknown;
    constructor(type: string, init?: { detail?: unknown }) {
      this.type = type;
      this.detail = init?.detail;
    }
  }

  const headEl = createFakeElement('head');
  const bodyEl = createFakeElement('body');
  if (options?.emptyShell) {
    bodyEl.classList.add('electron-chat-window');
  }
  for (const el of elementsById.values()) {
    if (!el.parentNode) {
      bodyEl.appendChild(el);
    }
  }

  const docTarget = createEventTarget();
  const docObj: Record<string, unknown> = Object.assign({} as Record<string, unknown>, docTarget, {
    readyState: 'complete',
    hidden: false,
    visibilityState: 'visible',
    currentScript: null as unknown,
    head: headEl,
    body: bodyEl,
    documentElement: Object.assign(createFakeElement('html'), {
      clientWidth: 1280,
      clientHeight: 720,
    }),
    getElementById(id: string) {
      if (elementsById.has(id)) return elementsById.get(id)!;
      const walk = (node: FakeElement): FakeElement | null => {
        if (node.id === id) return node;
        for (const child of node.children) {
          const found = walk(child);
          if (found) return found;
        }
        return null;
      };
      return walk(bodyEl) ?? walk(headEl);
    },
    querySelector(selector: string) {
      const results = (docObj.querySelectorAll as (s: string) => FakeElement[])(selector);
      return results[0] ?? null;
    },
    querySelectorAll(selector: string) {
      const results: FakeElement[] = [];
      const seen = new Set<FakeElement>();
      const pushIfMatch = (el: FakeElement) => {
        if (!seen.has(el) && matchesSimpleSelector(el, selector)) {
          seen.add(el);
          results.push(el);
        }
      };
      for (const el of elementsById.values()) {
        pushIfMatch(el);
      }
      for (const el of bodyEl.querySelectorAll(selector)) {
        pushIfMatch(el);
      }
      return results;
    },
    createElement(tag: string) {
      return createFakeElement(tag);
    },
  });

  const scheduleTimer = (fn: () => void, delayMs = 0): number => {
    const id = nextTimerId;
    nextTimerId += 1;
    activeTimers.set(id, { fn, delayMs: Math.max(0, Number(delayMs) || 0) });
    return id;
  };
  const cancelTimer = (id: number) => {
    activeTimers.delete(id);
  };

  const winTarget = createEventTarget();
  const winObj: EventTargetLike & Record<string, unknown> = Object.assign(
    {} as EventTargetLike & Record<string, unknown>,
    winTarget,
    {
    document: docObj,
    console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
    location: {
      pathname,
      origin: 'http://localhost:48911',
      protocol: 'http:',
      search: '',
      href: `http://localhost:48911${pathname}`,
    },
    innerWidth: 1280,
    innerHeight: 720,
    screenX: 0,
    screenY: 0,
    lanlan_config: options?.emptyShell ? undefined : { lanlan_name: 'Neko', model_type: 'live2d' },
    appConst: {},
    appUtils: { isMobile: () => false },
    CustomEvent: FakeCustomEvent,
    URL,
    URLSearchParams,
    localStorage: {
      getItem: () => null,
      setItem: () => {},
      removeItem: () => {},
    },
    sessionStorage: {
      getItem: () => null,
      setItem: () => {},
      removeItem: () => {},
    },
    navigator: { language: 'zh-CN' },
    performance: { now: () => 100 },
    setTimeout: scheduleTimer,
    clearTimeout: cancelTimer,
    setInterval: scheduleTimer,
    clearInterval: cancelTimer,
    requestAnimationFrame: (fn: () => void) => scheduleTimer(fn, 16),
    cancelAnimationFrame: cancelTimer,
    getComputedStyle: (el: FakeElement) => ({
      display: String(el?.style?.display || 'block'),
      visibility: String(el?.style?.visibility || 'visible'),
      opacity: String(el?.style?.opacity || '1'),
      pointerEvents: String(el?.style?.getPropertyValue?.('pointer-events') || 'auto'),
    }),
  });

  if (options?.pointerGate) {
    winObj.NekoPointerGate = options.pointerGate;
  }

  if (!omit.has('appState')) {
    winObj.appState = {
      dom: {},
      lanlan_name: 'Neko',
      isRecording: false,
      voiceChatActive: false,
      voiceStartPending: false,
      isSwitchingMode: false,
      isTextSessionActive: false,
      focusModeEnabled: false,
      proactiveChatEnabled: false,
      proactiveVisionEnabled: false,
    };
  }

  winObj.window = winObj;

  const sandbox: Record<string, unknown> = {
    window: winObj,
    document: docObj,
    console: winObj.console,
    CustomEvent: FakeCustomEvent,
    URL,
    URLSearchParams,
    Date,
    Math,
    Object,
    Array,
    String,
    Number,
    Boolean,
    JSON,
    Promise,
    Set,
    Map,
    setTimeout: winObj.setTimeout,
    clearTimeout: winObj.clearTimeout,
    setInterval: winObj.setInterval,
    clearInterval: winObj.clearInterval,
    requestAnimationFrame: winObj.requestAnimationFrame,
    cancelAnimationFrame: winObj.cancelAnimationFrame,
    getComputedStyle: winObj.getComputedStyle,
    localStorage: winObj.localStorage,
    sessionStorage: winObj.sessionStorage,
    lanlan_config: winObj.lanlan_config,
  };
  const context = vm.createContext(sandbox);

  return {
    win: winObj,
    doc: docObj,
    body: bodyEl,
    context,
    elementsById,
    activeTimerCount: () => activeTimers.size,
    getWinListenerCount: (type: string) => winTarget.getListenerCount(type),
  };
}

describe('ui app-shell domain contract (1B-C2)', () => {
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
    tempOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-ui-test-'));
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

  it('declares exact required globals for ui domain and rejects missing appState', () => {
    expect(UI_DOMAIN).toBe('ui');
    expect(UI_REQUIRED_GLOBALS).toEqual(['appState']);

    const host: Record<string, unknown> = {};
    const registry = createAppShellRegistry(host);
    registerUiDomain(registry);
    expect(registry.hasDomain('ui')).toBe(true);
    expect(registry.isDomainInitialized('ui')).toBe(false);
    expect(() => registry.initDomain('ui')).toThrow(
      /Domain "ui" missing required global\(s\): appState/,
    );
  });

  it.each([
    ['neko-pet-shell.iife.js', 'pet'],
    ['neko-chat-shell.iife.js', 'chat'],
  ])(
    '%s evaluates on a bare window={} with strictly zero side effects',
    (_fileName, kind) => {
      const code = kind === 'pet' ? petCode : chatCode;
      const bareWindow: Record<string, unknown> = {};
      bareWindow.window = bareWindow;
      const context = vm.createContext({ window: bareWindow });

      expect(() => vm.runInContext(code, context)).not.toThrow();

      const registry = bareWindow[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(registry).toBeDefined();
      expect(registry.hasDomain('ui')).toBe(true);
      expect(registry.isDomainInitialized('ui')).toBe(false);
      expect(bareWindow.appUi).toBeUndefined();
      expect('__appUiParts' in bareWindow).toBe(false);
      expect(Object.keys(bareWindow).sort()).toEqual([
        APP_SHELL_REGISTRY_GLOBAL,
        'window',
      ]);
    },
  );

  it.each([
    ['neko-pet-shell.iife.js', 'pet'],
    ['neko-chat-shell.iife.js', 'chat'],
  ])(
    '%s fails fast via init.js when appState is missing and initializes idempotently when present',
    (_fileName, kind) => {
      const code = kind === 'pet' ? petCode : chatCode;

      const missingEnv = createUiSandbox({
        pathname: kind === 'pet' ? '/' : '/chat',
        omitGlobals: ['appState'],
      });
      vm.runInContext(code, missingEnv.context);
      const missingRegistry = missingEnv.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(missingRegistry.isDomainInitialized('ui')).toBe(false);
      expect(missingEnv.getWinListenerCount('neko:goodbye-state-cleared')).toBe(0);

      missingEnv.doc.currentScript = { dataset: { initDomain: 'ui' } };
      expect(() => vm.runInContext(initCode, missingEnv.context)).toThrow(
        /Domain "ui" missing required global\(s\): appState/,
      );
      expect(missingRegistry.isDomainInitialized('ui')).toBe(false);
      expect(missingEnv.win.appUi).toBeUndefined();

      const readyEnv = createUiSandbox({
        pathname: kind === 'pet' ? '/' : '/chat',
        emptyShell: kind === 'chat',
      });
      vm.runInContext(code, readyEnv.context);
      readyEnv.doc.currentScript = { dataset: { initDomain: 'ui' } };
      vm.runInContext(initCode, readyEnv.context);

      const registry = readyEnv.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(registry.isDomainInitialized('ui')).toBe(true);
      expect('__appUiParts' in readyEnv.win).toBe(false);

      const listenerCountAfterFirstInit = readyEnv.getWinListenerCount('neko:goodbye-state-cleared');
      expect(listenerCountAfterFirstInit).toBe(2);

      // Idempotent second init must return false and not duplicate listeners.
      expect(registry.initDomain('ui')).toBe(false);
      expect(readyEnv.getWinListenerCount('neko:goodbye-state-cleared')).toBe(
        listenerCountAfterFirstInit,
      );
    },
  );

  it('publishes all 17 public window.appUi APIs and status toast marker cleanly in both pet and empty-shell chat hosts', () => {
    for (const emptyShell of [false, true]) {
      const toastEl = createFakeElement('div', 'status-toast');
      const env = createUiSandbox({
        pathname: emptyShell ? '/chat' : '/',
        emptyShell,
        elementsById: { 'status-toast': toastEl },
      });
      env.win.t = (key: string) => key;
      vm.runInContext(emptyShell ? chatCode : petCode, env.context);
      env.doc.currentScript = { dataset: { initDomain: 'ui' } };
      vm.runInContext(initCode, env.context);

      const appUi = env.win.appUi as Record<string, unknown>;
      expect(appUi).toBeDefined();
      for (const methodName of [
        'restoreGoodbyeResourceSuspend',
        'completeGoodbyeResourceSuspend',
        'showStatusToast',
        'showVoicePreparingToast',
        'hideVoicePreparingToast',
        'showProminentNotice',
        'showSurveyModal',
        'showReadyToSpeakToast',
        'syncFloatingMicButtonState',
        'syncFloatingScreenButtonState',
        'hideLive2d',
        'showLive2d',
        'showCurrentModel',
        'initFloatingButtonListeners',
        'returnFromGoodbye',
        'ensureHiddenElements',
        'initFinalUiGuards',
      ]) {
        expect(typeof appUi[methodName], `appUi.${methodName}`).toBe('function');
      }

      for (const winFn of [
        'showStatusToast',
        'showProminentNotice',
        'showSurveyModal',
        'showVoicePreparingToast',
        'hideVoicePreparingToast',
        'showReadyToSpeakToast',
        'syncFloatingMicButtonState',
        'syncFloatingScreenButtonState',
        'isNekoGoodbyeResourceSuspended',
        'isNekoGoodbyeResourceSuspendingOrSuspended',
        'hideLive2d',
        'showLive2d',
        'showCurrentModel',
        'isNekoModelCatTransitionActive',
        'playNekoModelCatTransition',
        'getNekoGoodbyeIdleAppearance',
        'hideNekoReturnBallContainer',
        'hideAllNekoReturnBallContainers',
        'ensureHiddenElements',
      ]) {
        expect(typeof env.win[winFn], `window.${winFn}`).toBe('function');
      }

      const toastFn = env.win.showStatusToast as ((msg: string, ms?: number) => void) & {
        __nekoDomStatusToast?: boolean;
      };
      expect(toastFn.__nekoDomStatusToast).toBe(true);
      expect(() => toastFn('Hello Neko', 1500)).not.toThrow();
      expect(toastEl.querySelector('#status-toast-text')?.textContent ?? toastEl.children[0]?.textContent).toBe(
        'Hello Neko',
      );
      expect(() => (appUi.ensureHiddenElements as () => void)()).not.toThrow();
    }
  });

  it('preserves #4969 NekoPointerGate goodbye blocking and neko:goodbye-state-cleared recovery invariants', () => {
    const live2dCanvas = createFakeElement('canvas', 'live2d-canvas');
    const vrmContainer = createFakeElement('div', 'vrm-container');
    const vrmCanvas = createFakeElement('canvas', 'vrm-canvas');
    const mmdContainer = createFakeElement('div', 'mmd-container');
    const mmdCanvas = createFakeElement('canvas', 'mmd-canvas');
    const pngtuberContainer = createFakeElement('div', 'pngtuber-container');
    const pngtuberImage = createFakeElement('img', 'pngtuber-img-1');
    pngtuberImage.classList.add('pngtuber-image');
    pngtuberContainer.appendChild(pngtuberImage);
    const live2dPopup = createFakeElement('div', 'live2d-popup-settings');

    // Simulate an unrelated inline pointer-events: none on vrmCanvas (NOT blocked by 'goodbye')
    // while live2dCanvas and live2dPopup ARE blocked by 'goodbye'.
    vrmCanvas.style.setProperty('pointer-events', 'none');

    const heldTokens = new WeakMap<FakeElement, Set<string>>();
    const gateCalls: Array<{
      id: string;
      token: string;
      blocked: boolean;
      options: Record<string, unknown> | undefined;
    }> = [];

    const pointerGate = {
      setElementBlocked(
        el: FakeElement,
        token: string,
        blocked: boolean,
        opts?: Record<string, unknown>,
      ) {
        gateCalls.push({ id: el.id || el.className, token, blocked, options: opts });
        let tokens = heldTokens.get(el);
        if (!tokens) {
          tokens = new Set<string>();
          heldTokens.set(el, tokens);
        }
        if (blocked) {
          tokens.add(token);
        } else {
          tokens.delete(token);
        }
      },
      isElementBlocked(el: FakeElement, token: string) {
        return heldTokens.get(el)?.has(token) ?? false;
      },
    };

    heldTokens.set(live2dCanvas, new Set(['goodbye']));
    heldTokens.set(live2dPopup, new Set(['goodbye']));
    heldTokens.set(pngtuberContainer, new Set(['goodbye']));
    heldTokens.set(pngtuberImage, new Set(['goodbye']));

    const env = createUiSandbox({
      pathname: '/',
      pointerGate,
      elementsById: {
        'live2d-canvas': live2dCanvas,
        'vrm-container': vrmContainer,
        'vrm-canvas': vrmCanvas,
        'mmd-container': mmdContainer,
        'mmd-canvas': mmdCanvas,
        'pngtuber-container': pngtuberContainer,
        'live2d-popup-settings': live2dPopup,
      },
    });

    vm.runInContext(petCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'ui' } };
    vm.runInContext(initCode, env.context);

    // Triggering neko:goodbye-state-cleared must invoke clearGoodbyePointerBlocks().
    env.win.dispatchEvent({ type: 'neko:goodbye-state-cleared' });

    const findCall = (id: string) => gateCalls.find((c) => c.id === id);

    // Elements held by 'goodbye' receive clearLegacyInlineNone: true.
    expect(findCall('live2d-canvas')).toEqual({
      id: 'live2d-canvas',
      token: 'goodbye',
      blocked: false,
      options: { clearLegacyInlineNone: true },
    });
    expect(findCall('live2d-popup-settings')).toEqual({
      id: 'live2d-popup-settings',
      token: 'goodbye',
      blocked: false,
      options: { clearLegacyInlineNone: true },
    });
    expect(findCall('pngtuber-img-1')).toEqual({
      id: 'pngtuber-img-1',
      token: 'goodbye',
      blocked: false,
      options: { clearLegacyInlineNone: true },
    });

    // Element NOT held by 'goodbye' must NOT pass clearLegacyInlineNone: true.
    expect(findCall('vrm-canvas')).toEqual({
      id: 'vrm-canvas',
      token: 'goodbye',
      blocked: false,
      options: undefined,
    });

    // #pngtuber-container root passthrough must NOT pass clearLegacyInlineNone: true.
    expect(findCall('pngtuber-container')).toEqual({
      id: 'pngtuber-container',
      token: 'goodbye',
      blocked: false,
      options: undefined,
    });
  });

  it('handles neko:goodbye-idle-appearance updates and fallback pointer-block clearing without NekoPointerGate', () => {
    const live2dCanvas = createFakeElement('canvas', 'live2d-canvas');
    live2dCanvas.setAttribute('data-neko-pe-blocked', 'true');
    live2dCanvas.style.setProperty('pointer-events', 'none', 'important');

    const vrmCanvas = createFakeElement('canvas', 'vrm-canvas');
    vrmCanvas.style.setProperty('pointer-events', 'none');

    const env = createUiSandbox({
      pathname: '/',
      elementsById: {
        'live2d-canvas': live2dCanvas,
        'vrm-canvas': vrmCanvas,
      },
    });
    vm.runInContext(petCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'ui' } };
    vm.runInContext(initCode, env.context);

    // Fallback clearing without NekoPointerGate: only element with data-neko-pe-blocked="true"
    // has its inline pointer-events: none cleared.
    env.win.dispatchEvent({ type: 'neko:goodbye-state-cleared' });
    expect(live2dCanvas.getAttribute('data-neko-pe-blocked')).toBeNull();
    expect(live2dCanvas.style.getPropertyValue('pointer-events')).toBe('');
    expect(vrmCanvas.style.getPropertyValue('pointer-events')).toBe('none');

    // Idle appearance event toggles between 'cat' and 'ball'.
    const getAppearance = env.win.getNekoGoodbyeIdleAppearance as () => string;
    expect(getAppearance()).toBe('cat');
    env.win.dispatchEvent({
      type: 'neko:goodbye-idle-appearance',
      detail: { mode: 'ball', reason: 'test' },
    });
    expect(getAppearance()).toBe('ball');
    expect(env.win.__nekoGoodbyeIdleAppearance).toBe('ball');
  });

  it('resolves returnFromGoodbye immediately when idle and preserves transition active state contract', async () => {
    const env = createUiSandbox({ pathname: '/' });
    vm.runInContext(petCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'ui' } };
    vm.runInContext(initCode, env.context);

    const appUi = env.win.appUi as {
      returnFromGoodbye: (opts?: Record<string, unknown>) => Promise<boolean>;
    };
    const isTransitionActive = env.win.isNekoModelCatTransitionActive as (dir?: string) => boolean;
    const isSuspended = env.win.isNekoGoodbyeResourceSuspended as () => boolean;

    expect(isTransitionActive()).toBe(false);
    expect(isSuspended()).toBe(false);
    await expect(appUi.returnFromGoodbye({ source: 'unit-test' })).resolves.toBe(true);
  });
});
