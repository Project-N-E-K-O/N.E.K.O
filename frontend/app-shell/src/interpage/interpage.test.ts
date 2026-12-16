import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import vm from 'node:vm';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { APP_SHELL_REGISTRY_GLOBAL, createAppShellRegistry } from '../runtime-registry';
import {
  INTERPAGE_DOMAIN,
  INTERPAGE_REQUIRED_GLOBALS,
  registerInterpageDomain,
} from './listeners-and-api';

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
  };
}

function createMockCrossWindowBus() {
  const subscribers = new Map<string, Array<(envelope: Record<string, unknown>) => void>>();
  const published: Array<{ topic: string; payload: unknown; options: unknown }> = [];
  return {
    published,
    publish(topic: string, payload: unknown, options?: unknown) {
      published.push({ topic, payload, options });
      return { ok: true };
    },
    subscribe(topic: string, handler: (envelope: Record<string, unknown>) => void) {
      const list = subscribers.get(topic) ?? [];
      list.push(handler);
      subscribers.set(topic, list);
      return () => {
        const cur = subscribers.get(topic);
        if (!cur) return;
        const idx = cur.indexOf(handler);
        if (idx !== -1) cur.splice(idx, 1);
      };
    },
    emitIncoming(topic: string, payload: unknown) {
      const list = subscribers.get(topic) ?? [];
      for (const handler of list.slice()) {
        handler({ topic, payload, source: 'peer' });
      }
    },
    getTransportMode() {
      return 'electron-ipc';
    },
  };
}

function createInterpageSandbox(options?: {
  pathname?: string;
  omitGlobals?: ReadonlyArray<string>;
  reactChatWindowHost?: Record<string, unknown>;
  querySelector?: (selector: string) => unknown;
  querySelectorAll?: (selector: string) => unknown[];
}) {
  const pathname = options?.pathname ?? '/';
  const omit = new Set(options?.omitGlobals ?? []);
  const bus = createMockCrossWindowBus();
  const scheduledTimers: Array<() => void> = [];
  const localStorageMap = new Map<string, string>();
  const localStorageWrites: Array<[string, string]> = [];

  class FakeCustomEvent {
    type: string;
    detail: unknown;
    constructor(type: string, init?: { detail?: unknown }) {
      this.type = type;
      this.detail = init?.detail;
    }
  }

  const docTarget = createEventTarget();
  const bodyTarget = Object.assign(createEventTarget(), {
    classList: {
      add() {},
      remove() {},
      toggle() {},
      contains() {
        return false;
      },
    },
    appendChild() {},
    style: {} as Record<string, string>,
  });
  const docObj: Record<string, unknown> = Object.assign({} as Record<string, unknown>, docTarget, {
    hidden: false,
    visibilityState: 'visible',
    currentScript: null as unknown,
    body: bodyTarget,
    documentElement: {
      getAttribute() {
        return 'light';
      },
      classList: {
        add() {},
        remove() {},
        contains() {
          return false;
        },
      },
      style: {} as Record<string, string>,
    },
    getElementById() {
      return null;
    },
    querySelector(selector: string) {
      return options?.querySelector ? options.querySelector(selector) : null;
    },
    querySelectorAll(selector: string) {
      return options?.querySelectorAll ? options.querySelectorAll(selector) : [];
    },
    createElement() {
      return Object.assign(createEventTarget(), {
        style: {} as Record<string, string>,
        dataset: {} as Record<string, string>,
        classList: {
          add() {},
          remove() {},
          contains() {
            return false;
          },
        },
        appendChild() {},
        setAttribute() {},
        removeAttribute() {},
      });
    },
  });

  const winTarget = createEventTarget();
  const winObj: Record<string, unknown> = Object.assign({} as Record<string, unknown>, winTarget, {
    document: docObj,
    console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
    location: {
      pathname,
      origin: 'http://localhost:48911',
      search: '',
      href: `http://localhost:48911${pathname}`,
    },
    lanlan_config: { lanlan_name: 'Neko' },
    appConst: {},
    appUtils: { isMobile: () => false },
    reactChatWindowHost: options?.reactChatWindowHost ?? null,
    CustomEvent: FakeCustomEvent,
    localStorage: {
      getItem(key: string) {
        return localStorageMap.get(key) ?? null;
      },
      setItem(key: string, value: string) {
        localStorageWrites.push([key, String(value)]);
        localStorageMap.set(key, String(value));
      },
      removeItem(key: string) {
        localStorageMap.delete(key);
      },
    },
    sessionStorage: {
      getItem() {
        return null;
      },
      setItem() {},
      removeItem() {},
    },
    navigator: { language: 'zh-CN' },
    setTimeout(fn: () => void) {
      scheduledTimers.push(fn);
      return scheduledTimers.length;
    },
    clearTimeout() {},
    setInterval() {
      return 1;
    },
    clearInterval() {},
    requestAnimationFrame(fn: () => void) {
      scheduledTimers.push(fn);
      return scheduledTimers.length;
    },
    cancelAnimationFrame() {},
    getComputedStyle() {
      return { display: 'block', visibility: 'visible', opacity: '1' };
    },
  });

  if (!omit.has('appState')) {
    winObj.appState = {
      lanlan_name: 'Neko',
      isRecording: false,
      voiceChatActive: false,
      voiceStartPending: false,
    };
  }
  if (!omit.has('nekoCrossWindowBus')) {
    winObj.nekoCrossWindowBus = bus;
  }
  if (!omit.has('YuiGuideCommon')) {
    winObj.YuiGuideCommon = {
      createScopedTutorialResources() {
        return {
          addEventListener(
            target: EventTargetLike,
            type: string,
            handler: (...args: unknown[]) => void,
          ) {
            target.addEventListener(type, handler);
            return handler;
          },
          setTimeout(fn: () => void) {
            scheduledTimers.push(fn);
            return scheduledTimers.length;
          },
          clearTimeout() {},
          setInterval() {
            return 1;
          },
          clearInterval() {},
          destroy() {},
        };
      },
    };
  }

  winObj.window = winObj;

  const sandbox: Record<string, unknown> = {
    window: winObj,
    document: docObj,
    console: winObj.console,
    CustomEvent: FakeCustomEvent,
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
    localStorage: winObj.localStorage,
    sessionStorage: winObj.sessionStorage,
  };
  const context = vm.createContext(sandbox);

  function flushTimers(maxRounds = 10) {
    for (let round = 0; round < maxRounds && scheduledTimers.length > 0; round += 1) {
      const batch = scheduledTimers.splice(0, scheduledTimers.length);
      for (const fn of batch) {
        fn();
      }
    }
  }

  return {
    win: winObj,
    doc: docObj,
    bus,
    context,
    localStorageWrites,
    flushTimers,
  };
}

describe('interpage app-shell domain contract', () => {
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
    tempOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-interpage-test-'));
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

  it('declares the exact required globals for interpage domain registration', () => {
    expect(INTERPAGE_DOMAIN).toBe('interpage');
    expect(INTERPAGE_REQUIRED_GLOBALS).toEqual([
      'appState',
      'nekoCrossWindowBus',
      'YuiGuideCommon',
    ]);

    const host: Record<string, unknown> = {};
    const registry = createAppShellRegistry(host);
    registerInterpageDomain(registry);
    expect(registry.hasDomain('interpage')).toBe(true);
    expect(registry.isDomainInitialized('interpage')).toBe(false);
    expect(() => registry.initDomain('interpage')).toThrow(
      /Domain "interpage" missing required global\(s\): appState, nekoCrossWindowBus, YuiGuideCommon/,
    );
  });

  it.each([
    ['neko-pet-shell.iife.js', 'pet'],
    ['neko-chat-shell.iife.js', 'chat'],
  ])(
    '%s registers interpage lazily and fails fast when any required global is missing',
    (_fileName, kind) => {
      const code = kind === 'pet' ? petCode : chatCode;

      for (const missingGlobal of INTERPAGE_REQUIRED_GLOBALS) {
        const env = createInterpageSandbox({
          pathname: kind === 'pet' ? '/' : '/chat',
          omitGlobals: [missingGlobal],
        });
        vm.runInContext(code, env.context);

        const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
        expect(registry.hasDomain('interpage')).toBe(true);
        expect(registry.isDomainInitialized('interpage')).toBe(false);
        expect(env.win.appInterpage).toBeUndefined();
        expect('__appInterpageParts' in env.win).toBe(false);

        env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
        expect(() => vm.runInContext(initCode, env.context)).toThrow(
          new RegExp(`Domain "interpage" missing required global\\(s\\): ${missingGlobal}`),
        );
        expect(registry.isDomainInitialized('interpage')).toBe(false);
        expect(env.win.appInterpage).toBeUndefined();
      }
    },
  );

  it('publishes all 30 appInterpage methods + 17 window globals with zero __appInterpageParts and idempotent init', () => {
    const env = createInterpageSandbox({ pathname: '/' });
    vm.runInContext(petCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    const registry = env.win[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(registry.isDomainInitialized('interpage')).toBe(true);
    expect('__appInterpageParts' in env.win).toBe(false);

    const api = env.win.appInterpage as Record<string, unknown>;
    expect(api).toBeDefined();
    expect(api.nekoBroadcastChannel).toBeDefined();

    const expectedApiFunctions = [
      'handleModelReload',
      'resetToDefaultModel',
      'handleHideMainUI',
      'handleShowMainUI',
      'isMainUIHiddenByModelManager',
      'handleMemoryEdited',
      'cleanupLive2DOverlayUI',
      'cleanupVRMOverlayUI',
      'cleanupMMDOverlayUI',
      'cleanupPNGTuberOverlayUI',
      'syncVoiceChatComposerHidden',
      'shouldKeepVoiceComposerHidden',
      'applyVoiceComposerHiddenFromActive',
      'postVoiceChatComposerHiddenElectron',
      'handleVoiceChatComposerHiddenMessage',
      'requestVoiceChatComposerHiddenState',
      'consumePendingVoiceChatComposerHiddenMessage',
      'applyGoodbyeChatComposerHidden',
      'postGoodbyeChatComposerHiddenElectron',
      'handleGoodbyeChatComposerHiddenMessage',
      'postGoodbyeChatComposerHiddenState',
      'requestGoodbyeChatComposerHiddenState',
      'postCatLocalTextSubmit',
      'postIcebreakerBridgeEvent',
      'postIcebreakerChoiceSelected',
      'postIcebreakerFreeTextSubmitted',
      'isVoiceConfigSwitching',
      'waitForVoiceConfigSwitchReady',
      'applyTutorialChatIdentityOverride',
    ];
    for (const fnName of expectedApiFunctions) {
      expect(typeof api[fnName], `window.appInterpage.${fnName}`).toBe('function');
    }

    const expectedWindowGlobals = [
      'handleModelReload',
      'resetToDefaultModel',
      'handleHideMainUI',
      'handleShowMainUI',
      'isMainUIHiddenByModelManager',
      'cleanupLive2DOverlayUI',
      'cleanupVRMOverlayUI',
      'cleanupMMDOverlayUI',
      'cleanupPNGTuberOverlayUI',
      'syncVoiceChatComposerHidden',
      'shouldKeepVoiceComposerHidden',
      'applyGoodbyeChatComposerHidden',
      'postGoodbyeChatComposerHiddenState',
      'requestGoodbyeChatComposerHiddenState',
      'postCatLocalTextSubmit',
      'isVoiceConfigSwitching',
      'waitForVoiceConfigSwitchReady',
    ];
    for (const globalName of expectedWindowGlobals) {
      expect(typeof env.win[globalName], `window.${globalName}`).toBe('function');
    }

    // Second init.js invocation must be an idempotent no-op.
    const apiRef = env.win.appInterpage;
    vm.runInContext(initCode, env.context);
    expect(env.win.appInterpage).toBe(apiRef);
  });

  it('C4 site 1: flushPendingYuiGuideChatMessages opens chat window with explicit { source: "tutorial" }', () => {
    const openWindowCalls: unknown[] = [];
    const appended: unknown[] = [];
    const env = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        appendMessage(msg: unknown) {
          appended.push(msg);
          return true;
        },
        openWindow(opts?: unknown) {
          openWindowCalls.push(opts);
        },
      },
    });
    vm.runInContext(chatCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_append_chat_message',
      message: { id: 'tut-c4-1', role: 'assistant', text: 'hello' },
      timestamp: Date.now(),
    });
    env.flushTimers();

    expect(appended).toHaveLength(1);
    expect(openWindowCalls).toEqual([{ source: 'tutorial' }]);
  });

  it('C4 site 2: flushPendingIcebreakerBridgeActions opens chat window with explicit { source: "tutorial" }', () => {
    const openWindowCalls: unknown[] = [];
    const appended: unknown[] = [];
    const env = createInterpageSandbox({
      pathname: '/chat_full',
      reactChatWindowHost: {
        appendMessage(msg: unknown) {
          appended.push(msg);
          return true;
        },
        openWindow(opts?: unknown) {
          openWindowCalls.push(opts);
        },
      },
    });
    vm.runInContext(chatCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    env.bus.emitIncoming('interpage', {
      action: 'icebreaker_append_chat_message',
      lanlan_name: 'Neko',
      message: { id: 'ib-c4-2', role: 'assistant', text: 'icebreaker' },
      timestamp: Date.now(),
    });
    env.flushTimers();

    expect(appended).toHaveLength(1);
    expect(openWindowCalls).toEqual([{ source: 'tutorial' }]);
  });

  it('C4 site 3: ensureYuiGuideExternalChatExpanded opens minimized/closed chat with explicit { source: "tutorial" }', () => {
    const openWindowCalls: unknown[] = [];
    const env = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        isOpen: () => false,
        isMinimized: () => true,
        getChatSurfaceMode: () => 'minimized',
        openWindow(opts?: unknown) {
          openWindowCalls.push(opts);
        },
      },
    });
    vm.runInContext(chatCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_prepare_compact_chat',
      requestId: 'prep-c4-3',
      timestamp: Date.now(),
    });
    env.flushTimers();

    expect(openWindowCalls).toEqual([{ source: 'tutorial' }]);
  });

  it('yui_guide_click_avatar_tool_button clicks the DOM button directly without calling setAvatarToolMenuOpen', () => {
    let buttonClicks = 0;
    let hostMenuToggleCalls = 0;
    const openWindowCalls: unknown[] = [];
    const fakeButton = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        buttonClicks += 1;
      },
    };
    const env = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow(opts?: unknown) {
          openWindowCalls.push(opts);
        },
        setAvatarToolMenuOpen() {
          hostMenuToggleCalls += 1;
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return fakeButton;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [fakeButton];
        return [];
      },
    });
    vm.runInContext(chatCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    (env.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: {
        action: 'yui_guide_click_avatar_tool_button',
        reason: 'tutorial-step',
        timestamp: Date.now(),
      },
    });

    expect(buttonClicks).toBe(1);
    expect(hostMenuToggleCalls).toBe(0);
    expect(openWindowCalls).toEqual([{ source: 'tutorial' }]);
  });

  it('yui_guide_click_avatar_tool_button deduplicates across BroadcastChannel and native relay in both arrival orders', () => {
    for (const bcFirst of [true, false]) {
      let buttonClicks = 0;
      const openWindowCalls: unknown[] = [];
      const fakeButton = {
        disabled: false,
        getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
        click() {
          buttonClicks += 1;
        },
      };
      const env = createInterpageSandbox({
        pathname: '/chat',
        reactChatWindowHost: {
          openWindow(opts?: unknown) {
            openWindowCalls.push(opts);
          },
        },
        querySelector(selector) {
          if (selector === '.compact-input-tool-item-avatar button') return fakeButton;
          return null;
        },
        querySelectorAll(selector) {
          if (selector === '.compact-input-tool-item-avatar button') return [fakeButton];
          return [];
        },
      });
      vm.runInContext(chatCode, env.context);
      env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
      vm.runInContext(initCode, env.context);

      const cmd = {
        action: 'yui_guide_click_avatar_tool_button',
        reason: 'tutorial-step',
        tutorialRunId: 'run-dedup-1',
        timestamp: 777001,
      };
      const sendViaBc = () => env.bus.emitIncoming('interpage', { ...cmd });
      const sendViaRelay = () => (env.win.dispatchEvent as (evt: unknown) => boolean)({
        type: 'neko:tutorial-overlay-relay',
        detail: { ...cmd },
      });

      if (bcFirst) {
        sendViaBc();
        sendViaRelay();
      } else {
        sendViaRelay();
        sendViaBc();
      }

      expect(buttonClicks).toBe(1);
      expect(openWindowCalls).toEqual([{ source: 'tutorial' }]);
    }
  });

  it('yui_guide_click_avatar_tool_button rejects stale tutorialRunId and post-lifecycle-ended commands on both transports', () => {
    let buttonClicks = 0;
    const openWindowCalls: unknown[] = [];
    const fakeButton = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        buttonClicks += 1;
      },
    };
    const env = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow(opts?: unknown) {
          openWindowCalls.push(opts);
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return fakeButton;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [fakeButton];
        return [];
      },
    });
    vm.runInContext(chatCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    // Start then end tutorial run-ended-1.
    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-ended-1',
      timestamp: 888001,
    });
    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_ended',
      tutorialRunId: 'run-ended-1',
      reason: 'skip',
      timestamp: 888002,
    });

    // Late clicks for the ended run via both native relay and BroadcastChannel must be ignored.
    (env.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: {
        action: 'yui_guide_click_avatar_tool_button',
        tutorialRunId: 'run-ended-1',
        reason: 'late-relay',
        timestamp: 888003,
      },
    });
    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-ended-1',
      reason: 'late-bc',
      timestamp: 888004,
    });
    expect(buttonClicks).toBe(0);
    expect(openWindowCalls).toEqual([]);

    // Start a fresh run-active-2: ended run-ended-1 is still blocked, while run-active-2 executes.
    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-active-2',
      timestamp: 888005,
    });
    (env.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: {
        action: 'yui_guide_click_avatar_tool_button',
        tutorialRunId: 'run-ended-1',
        reason: 'stale-run-during-new-run',
        timestamp: 888006,
      },
    });
    expect(buttonClicks).toBe(0);

    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-active-2',
      reason: 'active-run-bc',
      timestamp: 888007,
    });
    expect(buttonClicks).toBe(1);
    expect(openWindowCalls).toEqual([{ source: 'tutorial' }]);
  });

  it('yui_guide_click_avatar_tool_button waits for async openWindow, re-checks lifecycle, and retries when button was initially unavailable', async () => {
    // Subcase A: button mounts only when async openWindow resolves; native duplicate in-flight & after completion must not double-click.
    let buttonMounted = false;
    let buttonClicks = 0;
    const openWindowCalls: unknown[] = [];
    let resolveOpen!: (value: unknown) => void;
    const fakeButton = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        buttonClicks += 1;
      },
    };
    const envA = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow(opts?: unknown) {
          openWindowCalls.push(opts);
          return new Promise((resolve) => {
            resolveOpen = resolve;
          });
        },
      },
      querySelector(selector) {
        if (buttonMounted && selector === '.compact-input-tool-item-avatar button') return fakeButton;
        return null;
      },
      querySelectorAll(selector) {
        if (buttonMounted && selector === '.compact-input-tool-item-avatar button') return [fakeButton];
        return [];
      },
    });
    vm.runInContext(chatCode, envA.context);
    envA.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envA.context);

    envA.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-async-1',
      timestamp: 889000,
    });

    const cmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-async-1',
      reason: 'async-expand',
      timestamp: 889001,
    };
    envA.bus.emitIncoming('interpage', cmd);
    // Duplicate over native relay while openWindow is still pending must not re-open or attach a second click.
    (envA.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: cmd,
    });
    expect(buttonClicks).toBe(0);
    expect(openWindowCalls).toEqual([{ source: 'tutorial' }]);

    buttonMounted = true;
    resolveOpen({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(buttonClicks).toBe(1);

    // Late duplicate after successful click must be deduplicated.
    (envA.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: cmd,
    });
    expect(buttonClicks).toBe(1);

    // Subcase B: tutorial ends while async openWindow is still pending -> 0 clicks after resolution.
    let resolveOpenB!: (value: unknown) => void;
    let clicksB = 0;
    let mountedB = false;
    const btnB = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksB += 1;
      },
    };
    const envB = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow() {
          return new Promise((resolve) => {
            resolveOpenB = resolve;
          });
        },
      },
      querySelector(selector) {
        if (mountedB && selector === '.compact-input-tool-item-avatar button') return btnB;
        return null;
      },
      querySelectorAll(selector) {
        if (mountedB && selector === '.compact-input-tool-item-avatar button') return [btnB];
        return [];
      },
    });
    vm.runInContext(chatCode, envB.context);
    envB.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envB.context);

    envB.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-async-end',
      timestamp: 889100,
    });
    envB.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-async-end',
      reason: 'cancelled-while-opening',
      timestamp: 889101,
    });
    envB.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_ended',
      tutorialRunId: 'run-async-end',
      reason: 'skip',
      timestamp: 889102,
    });
    mountedB = true;
    resolveOpenB({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksB).toBe(0);

    // Subcase C: synchronous openWindow without button mounted does not mark command completed; retry after mount clicks once.
    let clicksC = 0;
    let mountedC = false;
    const btnC = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksC += 1;
      },
    };
    const envC = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow() {
          return undefined;
        },
      },
      querySelector(selector) {
        if (mountedC && selector === '.compact-input-tool-item-avatar button') return btnC;
        return null;
      },
      querySelectorAll(selector) {
        if (mountedC && selector === '.compact-input-tool-item-avatar button') return [btnC];
        return [];
      },
    });
    vm.runInContext(chatCode, envC.context);
    envC.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envC.context);

    const retryCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-retry-c',
      reason: 'late-mount',
      timestamp: 889201,
    };
    envC.bus.emitIncoming('interpage', retryCmd);
    expect(clicksC).toBe(0);

    mountedC = true;
    (envC.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: retryCmd,
    });
    expect(clicksC).toBe(1);

    // Now completed -> subsequent duplicate is ignored.
    envC.bus.emitIncoming('interpage', retryCmd);
    expect(clicksC).toBe(1);

    // Subcase D: async openWindow resolving { opened: false, deferred: 'model-pending' } does not click and preserves retry.
    let clicksD = 0;
    let mountedD = false;
    let openAttemptD = 0;
    let resolveOpenD1!: (val: unknown) => void;
    let resolveOpenD2!: (val: unknown) => void;
    const btnD = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksD += 1;
      },
    };
    const envD = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow() {
          openAttemptD += 1;
          return new Promise((resolve) => {
            if (openAttemptD === 1) resolveOpenD1 = resolve;
            else resolveOpenD2 = resolve;
          });
        },
      },
      querySelector(selector) {
        if (mountedD && selector === '.compact-input-tool-item-avatar button') return btnD;
        return null;
      },
      querySelectorAll(selector) {
        if (mountedD && selector === '.compact-input-tool-item-avatar button') return [btnD];
        return [];
      },
    });
    vm.runInContext(chatCode, envD.context);
    envD.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envD.context);

    const deferredCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-d',
      reason: 'deferred-open',
      timestamp: 889301,
    };
    envD.bus.emitIncoming('interpage', deferredCmd);
    mountedD = true;
    resolveOpenD1({ opened: false, deferred: 'model-pending' });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksD).toBe(0);

    // Retry succeeds cleanly because deferred open did not mark command completed.
    mountedD = false;
    (envD.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: deferredCmd,
    });
    mountedD = true;
    resolveOpenD2({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksD).toBe(1);

    // Subcase E: button mounted while disabled (e.g. CompactToolHangers before open) must not click or mark completed,
    // then clicks once after async openWindow resolves and enables the button (and ignores aria-disabled="true" too).
    let clicksE = 0;
    let resolveOpenE!: (val: unknown) => void;
    const btnE = {
      disabled: true,
      ariaDisabled: 'true' as string | null,
      inEditMode: false,
      getAttribute(name: string) {
        if (name === 'aria-disabled') return this.ariaDisabled;
        return null;
      },
      closest(selector: string) {
        if (
          this.inEditMode
          && (selector.includes('[data-hang-editing="true"]') || selector.includes('[data-compact-tool-editing="true"]'))
        ) {
          return {};
        }
        return null;
      },
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksE += 1;
      },
    };
    const envE = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow() {
          return new Promise((resolve) => {
            resolveOpenE = resolve;
          });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnE;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnE];
        return [];
      },
    });
    vm.runInContext(chatCode, envE.context);
    envE.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envE.context);

    const disabledCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-disabled-e',
      reason: 'wait-until-enabled',
      timestamp: 889401,
    };
    envE.bus.emitIncoming('interpage', disabledCmd);
    expect(clicksE).toBe(0);

    // Once openWindow resolves and enables the button, the deferred click executes once.
    btnE.disabled = false;
    btnE.ariaDisabled = null;
    resolveOpenE({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksE).toBe(1);

    // Completed after enabled click -> subsequent duplicate ignored.
    (envE.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: disabledCmd,
    });
    expect(clicksE).toBe(1);

    // Also confirm aria-disabled="true" alone blocks synchronous click without marking completed.
    btnE.disabled = false;
    btnE.ariaDisabled = 'true';
    const ariaDisabledCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-disabled-e',
      reason: 'aria-disabled-check',
      timestamp: 889402,
    };
    envE.bus.emitIncoming('interpage', ariaDisabledCmd);
    expect(clicksE).toBe(1);
    btnE.ariaDisabled = null;
    resolveOpenE({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksE).toBe(2);

    // Also confirm toolbar edit mode ([data-hang-editing="true"]) blocks clicking without marking completed,
    // so tutorial relay never triggers item removal in CompactToolHangers edit mode.
    btnE.disabled = false;
    btnE.ariaDisabled = null;
    btnE.inEditMode = true;
    const editModeCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-disabled-e',
      reason: 'edit-mode-check',
      timestamp: 889403,
    };
    envE.bus.emitIncoming('interpage', editModeCmd);
    expect(clicksE).toBe(2);

    // Leaving edit mode before deferred openWindow resolves lets the click execute once and mark completed.
    btnE.inEditMode = false;
    resolveOpenE({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksE).toBe(3);

    // Subsequent duplicate of completed edit-mode command is ignored.
    (envE.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: editModeCmd,
    });
    expect(clicksE).toBe(3);
  });

  it('replays buffered tutorial chat messages to late-opened /chat_full on yui_guide_chat_ready with zero localStorage writes', () => {
    const env = createInterpageSandbox({ pathname: '/' });
    vm.runInContext(petCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    const api = env.win.appInterpage as {
      nekoBroadcastChannel: { postMessage(msg: Record<string, unknown>): unknown };
    };
    api.nekoBroadcastChannel.postMessage({
      action: 'yui_guide_append_chat_message',
      message: { id: 'replay-1', role: 'assistant', text: 'buffered line' },
      timestamp: 5000,
    });

    const beforeReplayCount = env.bus.published.length;
    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_chat_ready',
      timestamp: 5001,
    });

    const replayed = env.bus.published
      .slice(beforeReplayCount)
      .map((entry) => entry.payload as Record<string, unknown>);
    expect(replayed.some((msg) => msg.action === 'yui_guide_append_chat_message')).toBe(true);
    expect(env.localStorageWrites).toEqual([]);
  });
});
