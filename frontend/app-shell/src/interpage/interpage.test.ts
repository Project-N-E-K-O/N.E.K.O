import vm from 'node:vm';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import type { ChatSurfaceCommand, ChatSurfaceSnapshot } from '@neko/shared-contracts';
import { createChatShellStateMachine } from '../chat-host/bootstrap-02-shell-state-machine';
import { createChatWindowLaunchCoordinator } from '../chat-host/bootstrap-03-launch-coordinator';
import { readFileSync } from 'node:fs';
import { readBuiltShell, repoPath } from '../../test/built-shell';
import type { InterpagePublicApi } from './bootstrap-resources-and-model-reload';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { APP_SHELL_REGISTRY_GLOBAL, createAppShellRegistry } from '../runtime-registry';
import {
  INTERPAGE_DOMAIN,
  INTERPAGE_REQUIRED_GLOBALS,
  registerInterpageDomain,
} from './listeners-and-api';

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
    emitIncoming(topic: string, payload: unknown, metadata: object = {}) {
      const list = subscribers.get(topic) ?? [];
      for (const handler of list.slice()) {
        handler({ topic, payload, source: 'peer', ...metadata });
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
  getElementById?: (id: string) => unknown;
  enableMutationObserver?: boolean;
  initialNowMs?: number;
}) {
  const pathname = options?.pathname ?? '/';
  const omit = new Set(options?.omitGlobals ?? []);
  const bus = createMockCrossWindowBus();
  let nextTimerId = 1;
  const activeTimers = new Map<number, { fn: () => void; delayMs: number; dueAt: number }>();
  const localStorageMap = new Map<string, string>();
  const localStorageWrites: Array<[string, string]> = [];
  let nowMs = typeof options?.initialNowMs === 'number' ? options.initialNowMs : Date.now();
  const useFakeClock = typeof options?.initialNowMs === 'number';
  const bodyClasses = new Set<string>();
  const activeObservers = new Set<{
    callback: (records: unknown[]) => void;
    observed: Array<{ target: unknown; config: unknown }>;
    disconnected: boolean;
  }>();

  class FakeMutationObserver {
    private state: {
      callback: (records: unknown[]) => void;
      observed: Array<{ target: unknown; config: unknown }>;
      disconnected: boolean;
    };
    constructor(callback: (records: unknown[]) => void) {
      this.state = { callback, observed: [], disconnected: false };
    }
    observe(target: unknown, config?: unknown) {
      this.state.disconnected = false;
      this.state.observed.push({ target, config });
      activeObservers.add(this.state);
    }
    disconnect() {
      this.state.disconnected = true;
      this.state.observed = [];
      activeObservers.delete(this.state);
    }
    takeRecords() {
      return [];
    }
  }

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
      add(...tokens: string[]) {
        for (const token of tokens) bodyClasses.add(token);
      },
      remove(...tokens: string[]) {
        for (const token of tokens) bodyClasses.delete(token);
      },
      toggle(token: string, force?: boolean) {
        if (force === true) {
          bodyClasses.add(token);
          return true;
        }
        if (force === false) {
          bodyClasses.delete(token);
          return false;
        }
        if (bodyClasses.has(token)) {
          bodyClasses.delete(token);
          return false;
        }
        bodyClasses.add(token);
        return true;
      },
      contains(token: string) {
        return bodyClasses.has(token);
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
    getElementById(id: string) {
      return options?.getElementById ? options.getElementById(id) : null;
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

  function scheduleTimer(fn: () => void, delayMs = 0): number {
    const id = nextTimerId;
    nextTimerId += 1;
    const safeDelay = Math.max(0, Number(delayMs) || 0);
    activeTimers.set(id, { fn, delayMs: safeDelay, dueAt: nowMs + safeDelay });
    return id;
  }

  function cancelTimer(id: number): void {
    activeTimers.delete(id);
  }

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
    ...(options?.enableMutationObserver ? { MutationObserver: FakeMutationObserver } : {}),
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
    setTimeout(fn: () => void, delayMs?: number) {
      return scheduleTimer(fn, delayMs);
    },
    clearTimeout(id: number) {
      cancelTimer(id);
    },
    setInterval() {
      return 1;
    },
    clearInterval() {},
    requestAnimationFrame(fn: () => void) {
      return scheduleTimer(fn, 16);
    },
    cancelAnimationFrame(id: number) {
      cancelTimer(id);
    },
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
        let destroyed = false;
        return {
          addEventListener(
            target: EventTargetLike,
            type: string,
            handler: (...args: unknown[]) => void,
          ) {
            target.addEventListener(type, handler);
            return handler;
          },
          setTimeout(fn: () => void, delayMs?: number) {
            return scheduleTimer(fn, delayMs);
          },
          clearTimeout(id: number) {
            cancelTimer(id);
          },
          setInterval() {
            return 1;
          },
          clearInterval() {},
          destroy() {
            destroyed = true;
          },
          isDestroyed() {
            return destroyed;
          },
        };
      },
    };
  }

  winObj.window = winObj;

  const FakeDate = useFakeClock
    ? Object.assign(
        function FakeDateCtor(...args: unknown[]) {
          if (args.length === 0) return new Date(nowMs);
          return new (Date as unknown as new (...a: unknown[]) => Date)(...args);
        },
        {
          now: () => nowMs,
          parse: Date.parse,
          UTC: Date.UTC,
        },
      )
    : Date;

  const sandbox: Record<string, unknown> = {
    window: winObj,
    document: docObj,
    console: winObj.console,
    CustomEvent: FakeCustomEvent,
    ...(options?.enableMutationObserver ? { MutationObserver: FakeMutationObserver } : {}),
    URLSearchParams,
    AbortController,
    Date: FakeDate,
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

  function popEarliestTimer(maxDueAt: number): { fn: () => void; delayMs: number; dueAt: number } | null {
    let earliestId: number | null = null;
    let earliestEntry: { fn: () => void; delayMs: number; dueAt: number } | null = null;
    for (const [id, entry] of activeTimers.entries()) {
      if (entry.dueAt <= maxDueAt) {
        if (
          !earliestEntry
          || entry.dueAt < earliestEntry.dueAt
          || (entry.dueAt === earliestEntry.dueAt && id < earliestId!)
        ) {
          earliestId = id;
          earliestEntry = entry;
        }
      }
    }
    if (earliestId === null || !earliestEntry) {
      return null;
    }
    activeTimers.delete(earliestId);
    return earliestEntry;
  }

  function runDueTimers(maxSteps = 500): number {
    let executed = 0;
    while (executed < maxSteps) {
      const entry = popEarliestTimer(nowMs);
      if (!entry) {
        break;
      }
      entry.fn();
      executed += 1;
    }
    return executed;
  }

  function advanceTimersByTime(ms: number, maxSteps = 500): number {
    const targetNow = nowMs + Math.max(0, Number(ms) || 0);
    let executed = 0;
    while (executed < maxSteps) {
      const entry = popEarliestTimer(targetNow);
      if (!entry) {
        break;
      }
      if (entry.dueAt > nowMs) {
        nowMs = entry.dueAt;
      }
      entry.fn();
      executed += 1;
    }
    if (targetNow > nowMs) {
      nowMs = targetNow;
    }
    return executed;
  }

  function flushTimers(maxRounds = 10) {
    for (let round = 0; round < maxRounds && activeTimers.size > 0; round += 1) {
      const entry = popEarliestTimer(Number.POSITIVE_INFINITY);
      if (!entry) {
        break;
      }
      if (entry.dueAt > nowMs) {
        nowMs = entry.dueAt;
      }
      entry.fn();
    }
  }

  function triggerMutations() {
    for (const observer of Array.from(activeObservers)) {
      if (!observer.disconnected) {
        observer.callback([]);
      }
    }
  }

  function advanceNow(ms: number) {
    nowMs += ms;
  }

  return {
    win: winObj,
    doc: docObj,
    bus,
    context,
    localStorageWrites,
    flushTimers,
    runDueTimers,
    advanceTimersByTime,
    triggerMutations,
    advanceNow,
    activeTimerCount: () => activeTimers.size,
    activeObserverCount: () => activeObservers.size,
    getWinListenerCount: (type: string) => winTarget.getListenerCount(type),
  };
}

describe('interpage app-shell domain contract', () => {
  let petCode = '';
  let chatCode = '';
  let initCode = '';

  beforeAll(() => {
    petCode = readBuiltShell('neko-pet-shell.iife.js');
    chatCode = readBuiltShell('neko-chat-shell.iife.js');
    initCode = readBuiltShell('init.js');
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

  // Exercise the built relay through both production transports and the actual
  // coordinator/state machine. Only the desktop command replies are synthetic.
  function desktopTutorial(pathname = '/chat', ensureBundleLoaded = () => Promise.resolve()) {
    const env = createInterpageSandbox({ pathname, initialNowMs: 100000 });
    const game = { owner: 'game', leaseId: 'game:round1', desiredPresentation: 'minimized' };
    const snapshot: ChatSurfaceSnapshot = {
      seq: 1, visible: true, surfaceMode: 'compact', effectiveSurfaceMode: 'minimized',
      ownerLease: game, basePresentation: 'minimized', suppressions: [],
      activeGameRoute: { gameType: 'soccer', roundKey: 'round1', active: true },
    };
    const commands: ChatSurfaceCommand[] = [];
    const machine = createChatShellStateMachine({
      parts: {}, window: {}, supportsSurfaceSnapshot: true,
      dispatchCommand(command) {
        commands.push(command);
        if (command.kind === 'acquire-lease') {
          const desiredPresentation = String(command.desiredPresentation);
          snapshot.ownerLease = { owner: 'tutorial', leaseId: String(command.leaseId), desiredPresentation };
          snapshot.effectiveSurfaceMode = desiredPresentation === 'expanded' ? 'compact' : 'minimized';
        }
        if (command.kind === 'release-lease' && command.leaseId === snapshot.ownerLease?.leaseId) {
          snapshot.ownerLease = game;
          snapshot.effectiveSurfaceMode = 'minimized';
        }
        snapshot.seq++;
        return { accepted: true, snapshot: { ...snapshot } };
      },
    });
    machine.applyAuthoritativeSnapshot(snapshot);
    const coordinator = createChatWindowLaunchCoordinator({
      parts: {}, shellStateMachine: machine, getOverlay: () => ({ hidden: false }),
      ensureBundleLoaded, isMounted: () => true, isElectronChatWindow: () => true,
    });
    const host = {
      appendMessage: vi.fn(() => true), getChatSurfaceMode: machine.getSurfaceMode, getShellState: machine.getState,
      openWindow: coordinator.openWindow, acquireLease: machine.acquireLease, renewLease: machine.renewLease,
      releaseLease: machine.releaseLease,
    };
    const native = {
      prepareExpandedForTutorial: vi.fn(async () => ({ ready: true })),
      restoreCollapsedAfterTutorial: vi.fn(),
    };
    env.win.reactChatWindowHost = host;
    env.win.nekoChatWindow = native;
    env.win.__NEKO_DESKTOP_RUNTIME__ = true;
    vm.runInContext(chatCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);
    let timestamp = 100000;
    const dispatch = env.win.dispatchEvent as (event: unknown) => boolean;
    function send(action: string, run = 'one', relay = false, data = {}) {
      const detail = { action: 'yui_guide_' + action, tutorialRunId: run, timestamp: ++timestamp, ...data };
      if (relay) dispatch({ type: 'neko:tutorial-overlay-relay', detail });
      else env.bus.emitIncoming('interpage', detail);
    }
    const prepare = (run = 'one', relay = false) => send('prepare_compact_chat', run, relay, { requestId: 'prep-' + run });
    const ready = () => env.bus.published.map(item => item.payload as Record<string, unknown>)
      .filter(item => item.action === 'yui_guide_compact_chat_ready');
    const update = (patch: Partial<ChatSurfaceSnapshot>) => {
      Object.assign(snapshot, patch);
      snapshot.seq++;
      machine.applyAuthoritativeSnapshot(snapshot);
    };
    return { env, host, native, machine, commands, dispatch, prepare, send, ready, update };
  }
  const settle = () => new Promise<void>(resolve => setImmediate(resolve));

  it('keeps a normal game folded for hints, expands for one preparation and renews only until restore', async () => {
    const { env, commands, host, native, machine, prepare, send, ready } = desktopTutorial();
    send('tutorial_lifecycle_started');
    send('append_chat_message', 'one', true, { message: { id: 'hint' } });
    env.runDueTimers();
    await settle();
    expect(host.appendMessage).toHaveBeenCalledOnce();
    expect(commands).toEqual([]);
    prepare();
    prepare('one', true);
    await settle();
    expect(commands).toMatchObject([
      { kind: 'acquire-lease', owner: 'tutorial', leaseId: 'tutorial:prep-one', desiredPresentation: 'expanded' },
      { kind: 'request-open', source: 'tutorial', requireExpanded: true },
    ]);
    expect(native.prepareExpandedForTutorial).toHaveBeenCalledOnce();
    expect(ready()).toMatchObject([{ ready: true, wasCollapsed: true }]);
    // The native completion echoes compact. Only a real user action may persist that change.
    machine.requestSurfaceMode('compact');
    expect(commands).toHaveLength(2);
    machine.requestSurfaceMode('compact', { source: 'user-ball-click' });
    expect(commands.at(-1)).toMatchObject({ kind: 'request-surface-mode', source: 'user-ball-click' });
    for (const ms of [15000, 16000]) {
      env.advanceTimersByTime(ms);
      await settle();
    }
    expect(commands.slice(3)).toMatchObject(Array(2).fill({ kind: 'renew-lease', leaseId: 'tutorial:prep-one' }));
    send('restore_compact_chat', '', true, { requestId: 'prep-one', wasCollapsed: true });
    send('tutorial_lifecycle_ended');
    await settle();
    env.advanceTimersByTime(31000);
    expect(commands.slice(5)).toMatchObject([{ kind: 'release-lease', owner: 'tutorial', leaseId: 'tutorial:prep-one' }]);
    expect(machine.getState().ownerLease?.owner).toBe('game');
    expect(native.restoreCollapsedAfterTutorial).not.toHaveBeenCalled();
    expect(ready()).toHaveLength(1);
  });

  it.each(['restore + end', 'end only', 'offline', 'next run', 'revoked', 'non-authoritative'])(
    'makes one bounded Yui release retry after two undelivered requests: %s', async scenario => {
      const { env, host, prepare, send, ready, update } = desktopTutorial();
      send('tutorial_lifecycle_started');
      prepare();
      await settle();
      expect(ready()).toMatchObject([{ requestId: 'prep-one', ready: true }]);
      const dropped = (): ReturnType<typeof host.releaseLease> => ({
        accepted: false, delegatedToHost: true, command: { kind: 'release-lease' },
        promise: Promise.reject(new Error('offline')),
      });
      const release = vi.spyOn(host, 'releaseLease').mockImplementationOnce(dropped).mockImplementationOnce(dropped);
      if (scenario === 'offline') release.mockImplementation(dropped);
      if (scenario !== 'end only') send('restore_compact_chat', 'one', true, { requestId: 'prep-one', wasCollapsed: true });
      send('tutorial_lifecycle_ended');
      await settle();
      expect(release).toHaveBeenCalledTimes(2);
      expect(host.getShellState().ownerLease?.leaseId).toBe('tutorial:prep-one');
      expect(host.getChatSurfaceMode()).toBe('compact');
      env.advanceTimersByTime(999);
      if (scenario === 'next run') {
        send('tutorial_lifecycle_started', 'two');
        prepare('two');
      } else if (scenario === 'revoked') update({ ownerLease: null });
      else if (scenario === 'non-authoritative') {
        vi.spyOn(host, 'getShellState').mockReturnValue({ ...host.getShellState(), authoritativeSnapshotActive: false });
      }
      if (scenario !== 'end only') {
        for (let i = 0; i < 20; i++) {
          send('restore_compact_chat', 'one', true, { requestId: 'prep-one', wasCollapsed: true });
          send('tutorial_lifecycle_ended', 'one');
        }
      }
      await settle();
      expect(release).toHaveBeenCalledTimes(2);
      env.advanceTimersByTime(1);
      await settle();
      if (scenario === 'restore + end' || scenario === 'end only') {
        expect(host.getShellState().ownerLease?.leaseId).toBe('game:round1');
        expect(host.getChatSurfaceMode()).toBe('minimized');
      }
      const attempts = ['next run', 'revoked', 'non-authoritative'].includes(scenario) ? 2 : 3;
      expect(release.mock.calls).toEqual(Array(attempts).fill(['tutorial', { leaseId: 'tutorial:prep-one' }]));
      for (const ms of [15000, 16000]) {
        env.advanceTimersByTime(ms);
        await settle();
      }
      expect(release).toHaveBeenCalledTimes(attempts);
      if (scenario === 'next run') expect(host.getShellState().ownerLease?.leaseId).toBe('tutorial:prep-two');
    },
  );

  it('waits for the chat host despite an early native bridge, then stops on a failed renewal', async () => {
    const { env, prepare, commands, native, host, ready } = desktopTutorial();
    const chatReady = env.bus.published.find(item =>
      (item.payload as Record<string, unknown>).action === 'yui_guide_chat_ready');
    expect(chatReady?.payload).toMatchObject({ supportsTutorialLease: true });
    delete env.win.reactChatWindowHost;
    prepare();
    env.advanceTimersByTime(100);
    expect(native.prepareExpandedForTutorial).not.toHaveBeenCalled();
    const renew = vi.fn(async () => ({ accepted: false, reason: 'lease-not-found' }));
    env.win.reactChatWindowHost = { ...host, renewLease: renew };
    env.advanceTimersByTime(50);
    await settle();
    expect(ready()).toMatchObject([{ ready: true }]);
    env.advanceTimersByTime(15000);
    await settle();
    env.advanceTimersByTime(30000);
    expect(renew).toHaveBeenCalledOnce();
    expect(commands.map(command => command.kind)).toEqual(['acquire-lease', 'request-open', 'release-lease']);
  });

  it('delivers native withdrawals without adopting a stale run on the home page', () => {
    const env = createInterpageSandbox();
    vm.runInContext(petCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);
    const home = env.win as unknown as Window;
    home.localStorage.setItem('yuiGuidePcOverlayRunId', 'current');
    const detail = { action: 'yui_guide_compact_chat_ready', requestId: 'old', tutorialRunId: 'previous', ready: false };
    const received = vi.fn();
    home.addEventListener('neko:yui-guide:compact-chat-ready', received);
    (env.win.dispatchEvent as (event: unknown) => boolean)({ type: 'neko:tutorial-overlay-relay', detail });
    expect(received).toHaveBeenCalledWith(expect.objectContaining({ detail }));
    expect(home.localStorage.getItem('yuiGuidePcOverlayRunId')).toBe('current');
  });

  it.each(['revoked', 'expired', 'pagehide'])('withdraws a ready guide on %s with the same run and request', async loss => {
    const { env, host, prepare, send, ready, commands, dispatch } = desktopTutorial();
    if (loss === 'revoked') vi.spyOn(host, 'renewLease').mockResolvedValue({ accepted: false, reason: 'lease-not-found' });
    if (loss === 'expired') vi.spyOn(host, 'renewLease').mockImplementation(() => new Promise(() => {}));
    prepare();
    await settle();
    send('set_compact_chat_fixed_layout', 'one', true, { fixed: true });
    if (loss === 'pagehide') dispatch({ type: 'pagehide' });
    else env.advanceTimersByTime(loss === 'expired' ? 30000 : 15000);
    await settle();
    expect(ready()).toMatchObject([
      { ready: true, tutorialRunId: 'one', requestId: 'prep-one' },
      { ready: false, tutorialRunId: 'one', requestId: 'prep-one' },
    ]);
    expect(commands.slice(2)).toMatchObject([{ kind: 'release-lease', leaseId: 'tutorial:prep-one' }]);
    expect((env.doc.body as HTMLElement).classList.contains('yui-guide-compact-chat-fixed')).toBe(false);
  });

  it('recovers from a transient renewal failure without folding the guide or reacquiring', async () => {
    const { env, host, prepare, commands } = desktopTutorial();
    const renew = vi.spyOn(host, 'renewLease').mockResolvedValueOnce({ accepted: false, error: 'busy' });
    prepare();
    await settle();
    env.advanceTimersByTime(15000);
    await settle();
    expect(renew).toHaveBeenCalledOnce();
    expect(commands.at(-1)?.kind).toBe('request-open');
    env.advanceTimersByTime(1000);
    await settle();
    expect(renew.mock.calls).toEqual(Array(2).fill(['tutorial', 'tutorial:prep-one']));
    expect(commands.map(command => command.kind)).toEqual(['acquire-lease', 'request-open', 'renew-lease']);
    env.advanceTimersByTime(15000);
    await settle();
    expect(renew).toHaveBeenCalledTimes(3);
  });

  it.each(['lost', 'rejected'])('does not extend the original deadline on %s renewal responses', async failure => {
    const { env, host, commands, prepare } = desktopTutorial();
    const renew = vi.spyOn(host, 'renewLease');
    if (failure === 'lost') renew.mockImplementation(() => new Promise(() => {}));
    else renew.mockRejectedValue(new Error('offline'));
    prepare();
    await settle();
    for (const ms of [15000, 1000, 3000, 10999]) {
      env.advanceTimersByTime(ms);
      await settle();
      expect(commands.at(-1)?.kind).toBe('request-open');
    }
    env.advanceTimersByTime(1);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:prep-one' });
    expect(renew).toHaveBeenCalledTimes(failure === 'lost' ? 1 : 3);
  });

  it.each(['denied', 'expired', 'taken-over', 'pagehide'])(
    'notifies the click runner once on involuntary loss (%s), even if release succeeds',
    async failure => {
      const { env, host, commands, update, dispatch } = desktopTutorial();
      const api = env.win.appInterpage as InterpagePublicApi;
      const lease = await api.prepareClickGuideChat('click-lost', new AbortController().signal);
      const lost = vi.fn();
      lease!.lost.addEventListener('abort', lost);
      if (failure === 'pagehide') {
        dispatch({ type: 'pagehide' });
      } else if (failure === 'taken-over') {
        update({ ownerLease: null });
        await expect(lease!.setPresentation('expanded')).resolves.toBe(false);
      } else {
        const renew = vi.spyOn(host, 'renewLease');
        if (failure === 'expired') renew.mockImplementation(() => new Promise(() => {}));
        else renew.mockResolvedValueOnce({ accepted: false, reason: 'lease-not-found' });
        env.advanceTimersByTime(15000);
        await settle();
        if (failure === 'expired') {
          expect(lost).not.toHaveBeenCalled();
          env.advanceTimersByTime(15000);
        }
      }
      expect(lost).toHaveBeenCalledOnce();
      await expect(lease!.release()).resolves.toBe(true);
      env.advanceTimersByTime(31000);
      expect(lost).toHaveBeenCalledOnce();
      expect(commands.filter(cmd => cmd.kind === 'release-lease')).toHaveLength(1);
    },
  );

  it('keeps a voluntary release and its late renewal separate from the next click run', async () => {
    const { env, host } = desktopTutorial();
    const api = env.win.appInterpage as InterpagePublicApi;
    const first = await api.prepareClickGuideChat('first', new AbortController().signal);
    let deny!: () => void;
    vi.spyOn(host, 'renewLease').mockImplementationOnce(() => new Promise(resolve => {
      deny = () => resolve({ accepted: false, reason: 'lease-not-found' });
    }));
    env.advanceTimersByTime(15000);
    await first!.release();
    const next = await api.prepareClickGuideChat('second', new AbortController().signal);
    deny();
    await settle();
    expect(first!.lost.aborted).toBe(false);
    expect(next!.lost.aborted).toBe(false);
    expect(await next!.setPresentation('minimized')).toBe(true);
    await next!.release();
  });

  it('does not extend the deadline when a click demonstration is rejected', async () => {
    const { env, host, commands } = desktopTutorial();
    const api = env.win.appInterpage as InterpagePublicApi;
    const lease = await api.prepareClickGuideChat('click-denied', new AbortController().signal);
    env.advanceNow(28000);
    vi.spyOn(host, 'acquireLease').mockReturnValueOnce({ accepted: false, reason: 'denied' });
    await expect(lease!.setPresentation('minimized')).resolves.toBe(false);
    env.advanceNow(3000);
    env.runDueTimers();
    await settle();
    expect(commands.slice(2)).toMatchObject([{ kind: 'release-lease', leaseId: 'tutorial:click-denied' }]);
  });

  it('ignores a stale renewal once the host confirms a click demonstration in the same slot', async () => {
    const { env, host, commands } = desktopTutorial();
    const api = env.win.appInterpage as InterpagePublicApi;
    const lease = await api.prepareClickGuideChat('click-reshow', new AbortController().signal);
    let reject!: () => void;
    vi.spyOn(host, 'renewLease').mockImplementationOnce(() => new Promise(resolve => {
      reject = () => resolve({ accepted: false, reason: 'lease-not-found' });
    }));
    env.advanceTimersByTime(15000);
    await expect(lease!.setPresentation('minimized')).resolves.toBe(true);
    reject();
    await settle();
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.slice(2)).toMatchObject([
      { kind: 'acquire-lease', desiredPresentation: 'minimized' },
      { kind: 'renew-lease', leaseId: 'tutorial:click-reshow' },
    ]);
  });

  it.each([false, true])('keeps the active lease when an older start arrives on the other transport (native=%s)', async relay => {
    const { env, host, send, prepare, commands } = desktopTutorial();
    const { localStorage } = env.win as unknown as Window;
    const key = 'yuiGuidePcOverlayRunId';
    // Cover both a normal start and a cold chat that received the preparation first.
    if (!relay) send('tutorial_lifecycle_started', 'current', !relay);
    prepare('current', !relay);
    await settle();
    env.advanceTimersByTime(6000); // well past delivery deduplication
    send('tutorial_lifecycle_started', 'old', relay, { timestamp: 99999 });
    expect(localStorage.getItem(key)).not.toBe('old');
    send('tutorial_lifecycle_started', 'old', relay, { timestamp: undefined });
    send('tutorial_lifecycle_ended', 'old', !relay);
    env.advanceTimersByTime(9000);
    await settle();
    expect(host.getShellState().ownerLease?.leaseId).toBe('tutorial:prep-current');
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toHaveLength(0);
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:prep-current' });

    send('tutorial_lifecycle_started', 'next', !relay);
    await settle();
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toMatchObject([{ leaseId: 'tutorial:prep-current' }]);
  });

  it.each([false, true])('accepts a published restart after clock rollback and ignores delayed starts (native=%s)', async relay => {
    const { env, host, send, prepare, ready, commands } = desktopTutorial();
    const { localStorage } = env.win as unknown as Window;
    const key = 'yuiGuidePcOverlayRunId';
    // Bind the first run from cold preparation and retire it via a replacement.
    prepare('superseded', relay);
    await settle();
    send('tutorial_lifecycle_started', 'ended', !relay);
    send('tutorial_lifecycle_ended', 'ended', relay);
    localStorage.setItem(key, 'current');
    send('tutorial_lifecycle_started', 'current', relay, { timestamp: 90000 });
    send('prepare_compact_chat', 'current', !relay, { timestamp: 90001, requestId: 'prep-current' });
    await settle();
    expect(ready().at(-1)).toMatchObject({ requestId: 'prep-current', ready: true });
    env.advanceTimersByTime(6000);
    for (const run of ['superseded', 'ended']) {
      // Even a second start sent later by the old publisher predates the clock change.
      send('tutorial_lifecycle_started', run, !relay, { timestamp: 100010 });
      send('tutorial_lifecycle_ended', run, relay);
    }
    env.advanceTimersByTime(9000);
    await settle();
    expect(localStorage.getItem(key)).toBe('current');
    expect(host.getShellState().ownerLease?.leaseId).toBe('tutorial:prep-current');
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toMatchObject([{ leaseId: 'tutorial:prep-superseded' }]);
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:prep-current' });
  });

  it('remembers a retired run even if the cold renderer only saw its end', async () => {
    const { env, send, prepare, commands } = desktopTutorial();
    send('tutorial_lifecycle_ended', 'ended', true);
    (env.win as unknown as Window).localStorage.setItem('yuiGuidePcOverlayRunId', 'current');
    send('tutorial_lifecycle_started', 'current', false, { timestamp: 90000 });
    prepare('current');
    await settle();
    send('tutorial_lifecycle_started', 'ended', true, { timestamp: 100000 });
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:prep-current' });
  });

  it('falls back to sender time when shared storage is unavailable', async () => {
    const { env, host, send, prepare, commands } = desktopTutorial();
    Object.defineProperty(env.win, 'localStorage', { get() { throw new Error('storage unavailable'); } });
    prepare('one');
    await settle();
    send('tutorial_lifecycle_started', 'older', true, { timestamp: 99999 });
    send('tutorial_lifecycle_started', 'tie', false, { timestamp: 100001 });
    expect(commands.some(cmd => cmd.kind === 'release-lease')).toBe(false);
    send('tutorial_lifecycle_started', 'next', true);
    prepare('next');
    await settle();
    expect(host.getShellState().ownerLease?.leaseId).toBe('tutorial:prep-next');
  });

  it('requires the published run ID to disambiguate a same-millisecond replacement', async () => {
    const { env, send, prepare, commands } = desktopTutorial();
    const { localStorage } = env.win as unknown as Window;
    const key = 'yuiGuidePcOverlayRunId';
    const stamp = { timestamp: 100001 };
    localStorage.setItem(key, 'current');
    send('tutorial_lifecycle_started', 'current', false, stamp);
    prepare('current');
    await settle();
    send('tutorial_lifecycle_started', 'old', true, stamp);
    expect(commands.some(cmd => cmd.kind === 'release-lease')).toBe(false);
    localStorage.setItem(key, 'next');
    // A second transport may replay the old start just as the publisher switches.
    send('tutorial_lifecycle_started', 'current', true, stamp);
    expect(localStorage.getItem(key)).toBe('next');
    send('tutorial_lifecycle_started', 'next', true, stamp);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:prep-current' });
    expect(localStorage.getItem(key)).toBe('next');
  });

  it.each([false, true])('stops the old retry but ignores a late unscoped end on the next guide (native=%s)', async relay => {
    const { env, host, prepare, commands, send } = desktopTutorial();
    const renew = vi.spyOn(host, 'renewLease').mockResolvedValueOnce({ accepted: false, error: 'busy' });
    prepare();
    await settle();
    env.advanceTimersByTime(15000);
    await settle();
    const { localStorage } = env.win as unknown as Window;
    localStorage.setItem('yuiGuidePcOverlayRunId', 'one');
    send('tutorial_lifecycle_ended', 'one', relay, { reason: 'pagehide' });
    expect(localStorage.getItem('yuiGuidePcOverlayRunId')).toBeNull();
    send('tutorial_lifecycle_started', 'two');
    prepare('two');
    await settle();
    env.advanceTimersByTime(14999);
    expect(host.getShellState().ownerLease?.leaseId).toBe('tutorial:prep-two');
    // Keep both ends inside the five-second deduplication window, with a renewal in between.
    const timestamp = 130000;
    localStorage.setItem('yuiGuidePcOverlayRunId', 'two');
    send('tutorial_lifecycle_ended', '', relay, { timestamp });
    await settle();
    expect(localStorage.getItem('yuiGuidePcOverlayRunId')).toBe('two');
    env.advanceTimersByTime(1);
    await settle();
    expect(renew.mock.calls).toEqual([['tutorial', 'tutorial:prep-one'], ['tutorial', 'tutorial:prep-two']]);
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toMatchObject([{ leaseId: 'tutorial:prep-one' }]);
    // The next Pet run can publish its ID before its start reaches the chat renderer.
    localStorage.setItem('yuiGuidePcOverlayRunId', 'three');
    const cleared: Array<string | undefined> = [];
    env.win.nekoTutorialOverlay = {
      async clear({ tutorialRunId }: { tutorialRunId?: string }) {
        cleared.push(tutorialRunId);
        if (relay) throw new Error('transport');
        return { stale: true };
      },
    };
    send('tutorial_lifecycle_ended', 'two', relay, { timestamp });
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:prep-two' });
    expect(host.getShellState().ownerLease?.leaseId).toBe('game:round1');
    expect(cleared).toEqual(relay ? ['two', 'two'] : ['two']);
    expect(localStorage.getItem('yuiGuidePcOverlayRunId')).toBe('three');
  });

  it.each([false, true])('stops renewing when the home page disappears without restore or end (native=%s)', async relay => {
    const { env, host, commands, send, ready } = desktopTutorial();
    const { localStorage } = env.win as unknown as Window;
    const key = 'yuiGuidePcOverlayRunId';
    const requestId = 'watch-home';
    const listeners = env.getWinListenerCount('storage');
    send('tutorial_lifecycle_started', 'current', !relay);
    send('prepare_compact_chat', 'current', relay, { requestId, ownerHeartbeat: true });
    await settle();
    expect(ready()).toMatchObject([{ requestId, ready: true, ownerHeartbeat: true }]);
    expect(env.getWinListenerCount('storage')).toBe(listeners);
    send('compact_chat_heartbeat', 'current', relay, { requestId, sequence: 1 });
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:watch-home' });

    // Neither a replay on the other transport nor a different owner can prolong the grant.
    localStorage.setItem(key, 'successor');
    send('compact_chat_heartbeat', 'current', !relay, { requestId, sequence: 1 });
    send('compact_chat_heartbeat', 'old', relay, { requestId, sequence: 2 });
    send('compact_chat_heartbeat', 'current', relay, { requestId: 'old', sequence: 2 });
    env.advanceTimersByTime(15000);
    await settle();
    expect(host.getShellState().ownerLease?.leaseId).toBe('game:round1');
    expect(ready().at(-1)).toMatchObject({ requestId, tutorialRunId: 'current', ready: false });
    expect(localStorage.getItem(key)).toBe('successor');
    send('compact_chat_heartbeat', 'current', relay, { requestId, sequence: 3 });
    env.advanceTimersByTime(45000);
    await settle();
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toHaveLength(1);
    expect(commands.filter(cmd => cmd.kind === 'renew-lease')).toHaveLength(1);
    expect(localStorage.getItem(key)).toBe('successor');
  });

  it('does not renew an orphaned preparation if the home page never received ready', async () => {
    const { env, host, commands, send, ready } = desktopTutorial();
    send('prepare_compact_chat', 'cold', true, { requestId: 'lost-ready', ownerHeartbeat: true });
    await settle();
    expect(ready()).toMatchObject([{ ready: true, ownerHeartbeat: true }]);
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.filter(cmd => cmd.kind === 'renew-lease')).toHaveLength(0);
    expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:lost-ready' });
    expect(host.getShellState().ownerLease?.leaseId).toBe('game:round1');
    expect(ready().at(-1)).toMatchObject({ requestId: 'lost-ready', ready: false });
  });

  it.each([false, true])('requires the preparing desktop window to end a legacy lease (relay first=%s)', async relayFirst => {
    const { env, host, commands, send, dispatch, prepare } = desktopTutorial();
    const { localStorage, location } = env.win as unknown as Window;
    const tutorialRunId = 'legacy';
    const requestId = 'prep-legacy';
    const key = 'yuiGuidePcOverlayRunId';
    const owner = { senderRole: 'pet', senderId: 7, msgId: 10 };
    const start = { action: 'yui_guide_prepare_compact_chat', tutorialRunId, requestId, timestamp: 100001 };
    const unlock = { action: 'yui_guide_set_compact_chat_fixed_layout', tutorialRunId, fixed: false };
    const post = (payload: object, sender: object) => env.bus.emitIncoming('interpage', payload, sender);
    if (relayFirst) prepare(tutorialRunId, true);
    post(start, owner);
    await settle();

    // Another home or a retry can delete this key. Even the right value and
    // path cannot identify the document that acquired the lease.
    for (const path of ['/', '/index.html', '/' + encodeURIComponent('旧角色')]) {
      localStorage.setItem(key, tutorialRunId);
      localStorage.removeItem(key);
      dispatch({ type: 'storage', storageArea: localStorage, url: location.origin + path,
        key, oldValue: tutorialRunId, newValue: null });
    }
    post({ ...start, requestId: 'unrelated' }, { ...owner, senderId: 9, msgId: 11 });
    post(unlock, { ...owner, senderId: 9, msgId: 12 });
    post(unlock, { ...owner, senderRole: 'chat', msgId: 13 });
    post(unlock, { ...owner, msgId: 9 });
    post({ ...unlock, tutorialRunId: 'previous' }, { ...owner, msgId: 14 });
    post({ ...unlock, fixed: true }, { ...owner, msgId: 15 });
    send('set_compact_chat_fixed_layout', tutorialRunId, true, { fixed: false });
    for (let i = 0; i < 3; i++) {
      env.advanceTimersByTime(15000);
      await settle();
      expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:prep-legacy' });
    }

    // The original URL can still name a previous character. Only the
    // owner's teardown reaches us, without its restore and lifecycle end.
    env.win.appState = { lanlan_name: '新角色' };
    localStorage.setItem(key, tutorialRunId); // A delayed relay wrote the same run back.
    post(unlock, { ...owner, msgId: 16 });
    await settle();
    expect(localStorage.getItem(key)).toBeNull();
    expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:prep-legacy' });
    expect(host.getShellState().ownerLease?.leaseId).toBe('game:round1');

    send('tutorial_lifecycle_started', 'next');
    prepare('next');
    await settle();
    post(unlock, { ...owner, msgId: 17 });
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:prep-next' });
  });

  function legacyChat() {
    const page = desktopTutorial();
    const { localStorage } = page.env.win as unknown as Window;
    const key = 'yuiGuidePcOverlayRunId';
    const post = (senderId: number, msgId: number, payload: object) =>
      page.env.bus.emitIncoming('interpage', payload, { senderRole: 'pet', senderId, msgId });
    const start = (sender: number, seq: number, requestId: string, tutorialRunId = 'legacy', timestamp = seq) =>
      post(sender, seq, { action: 'yui_guide_prepare_compact_chat', tutorialRunId, requestId, timestamp });
    const unlock = (sender: number, seq: number) => post(sender, seq, {
      action: 'yui_guide_set_compact_chat_fixed_layout', tutorialRunId: 'legacy', fixed: false, timestamp: seq,
    });
    localStorage.setItem(key, 'legacy');
    return { ...page, start, unlock, key, localStorage };
  }

  it.each(['other run', 'duplicate timestamp'])('keeps the accepted sender while waiting for the host: %s', async scenario => {
    const { env, host, start, unlock, commands, ready, localStorage, key } = legacyChat();
    delete env.win.reactChatWindowHost;
    start(7, 10, 'original');
    env.advanceTimersByTime(100);
    if (scenario === 'other run') start(8, 11, 'rejected', 'other');
    else start(8, 11, 'rejected', 'legacy', 10);
    env.win.reactChatWindowHost = host;
    env.advanceTimersByTime(50);
    await settle();
    expect(ready()).toMatchObject([{ requestId: 'original', ready: true }]);
    unlock(8, 12);
    expect(commands.some(cmd => cmd.kind === 'release-lease')).toBe(false);
    unlock(7, 13);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:original' });
    expect(localStorage.getItem(key)).toBeNull();
  });

  it('binds a replacement request on the first bus delivery while the previous lease is active', async () => {
    const { start, unlock, env, commands, ready } = legacyChat();
    start(7, 10, 'first');
    await settle();
    start(8, 11, 'second');
    await settle();
    expect(ready().at(-1)).toMatchObject({ requestId: 'second', ready: true });
    unlock(7, 12);
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:second' });
    unlock(8, 13);
    await settle();
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toMatchObject([
      { leaseId: 'tutorial:first' }, { leaseId: 'tutorial:second' },
    ]);
  });

  it.each(['cold host', 'opening'])('honors a verified exit before ready: %s', async phase => {
    const { env, host, native, commands, ready, start, unlock, localStorage, key } = legacyChat();
    let finish!: (value: { ready: boolean }) => void;
    if (phase === 'cold host') delete env.win.reactChatWindowHost;
    else native.prepareExpandedForTutorial.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    start(7, 10, 'pending');
    env.advanceTimersByTime(100);
    await settle();
    unlock(7, 11);
    await settle();
    expect(localStorage.getItem(key)).toBeNull();
    if (phase === 'cold host') env.win.reactChatWindowHost = host;
    else {
      expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:pending' });
      finish({ ready: true });
    }
    env.advanceTimersByTime(30000);
    await settle();
    expect(ready().some(message => message.ready === true)).toBe(false);
    expect(commands.some(cmd => cmd.kind === 'renew-lease')).toBe(false);
    if (phase === 'cold host') expect(commands).toHaveLength(0);
  });

  it.each([false, true])('accepts an unscoped end for a legacy guide without a run ID (native=%s)', async relay => {
    const { send, host, ready, commands } = desktopTutorial();
    send('tutorial_lifecycle_started', '', relay);
    send('prepare_compact_chat', '', relay, { requestId: 'legacy' });
    await settle();
    expect(ready()).toMatchObject([{ requestId: 'legacy', ready: true }]);
    send('tutorial_lifecycle_ended', '', relay);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:legacy' });
    expect(host.getShellState().ownerLease?.leaseId).toBe('game:round1');
  });

  it('ignores the full renderer and never opens through drawing-guess suppression', async () => {
    const full = desktopTutorial('/chat_full');
    full.prepare();
    const game = desktopTutorial();
    game.update({ visible: false, suppressions: ['drawing-guess'], activeGameRoute: { active: true, gameType: 'drawing_guess' } });
    game.prepare();
    await settle();
    expect(full.commands).toEqual([]);
    expect(full.ready()).toEqual([]);
    expect(game.ready()).toMatchObject([{ ready: false }]);
    expect(game.commands).toEqual([]);
    expect(game.native.prepareExpandedForTutorial).not.toHaveBeenCalled();
  });

  function closedTutorial() {
    const page = desktopTutorial();
    page.update({ visible: false, suppressions: ['user-closed'] });
    return page;
  }

  it('opens a chat closed from the tray once the desktop lifts the closure', async () => {
    const { env, native, prepare, ready, commands, update } = closedTutorial();
    // The page bus delivers first. The relay that lifts the closure follows.
    prepare();
    await settle();
    expect(ready()).toEqual([]);
    expect(commands).toEqual([]);
    update({ visible: true, suppressions: [] });
    prepare('one', true);
    env.advanceTimersByTime(50);
    await settle();
    expect(commands.map(command => command.kind)).toEqual(['acquire-lease', 'request-open']);
    expect(native.prepareExpandedForTutorial).toHaveBeenCalledOnce();
    expect(ready()).toMatchObject([{ requestId: 'prep-one', ready: true }]);
  });

  it('does the same for a click guide', async () => {
    const { env, commands, update } = closedTutorial();
    const api = env.win.appInterpage as InterpagePublicApi;
    const preparation = api.prepareClickGuideChat('click', new AbortController().signal);
    await settle();
    expect(commands).toEqual([]);
    update({ visible: true, suppressions: [] });
    env.advanceTimersByTime(50);
    expect(await preparation).not.toBeNull();
    expect(commands.map(command => command.kind)).toEqual(['acquire-lease', 'request-open']);
  });

  async function pass(env: ReturnType<typeof closedTutorial>['env'], ms: number) {
    for (let elapsed = 0; elapsed < ms; elapsed += 50) {
      env.advanceTimersByTime(50);
      await settle();
    }
  }

  it('fails at the shared deadline and never opens a chat that stays closed', async () => {
    const { env, native, prepare, ready, commands, update } = closedTutorial();
    prepare();
    await pass(env, 4450);
    expect(ready()).toEqual([]);
    await pass(env, 50);
    expect(ready()).toMatchObject([{ requestId: 'prep-one', ready: false }]);
    // A reopen after the deadline belongs to the user, not to this guide.
    update({ visible: true, suppressions: [] });
    await pass(env, 200);
    expect(commands).toEqual([]);
    expect(native.prepareExpandedForTutorial).not.toHaveBeenCalled();
    expect(ready()).toHaveLength(1);
  });

  it('does not acquire the chat when a late poll wakes after the deadline', async () => {
    const { env, prepare, ready, commands, update } = closedTutorial();
    prepare();
    await settle();
    update({ visible: true, suppressions: [] });
    env.advanceTimersByTime(49);
    env.advanceNow(5000);
    env.runDueTimers(1);
    await settle();
    expect(commands).toEqual([]);
    expect(ready()).toMatchObject([{ requestId: 'prep-one', ready: false }]);
  });

  it.each(['drawing-guess', 'ended'])('stops waiting for a closed chat on %s', async reason => {
    const { env, send, prepare, ready, commands, update } = closedTutorial();
    prepare();
    await settle();
    if (reason === 'ended') send('tutorial_lifecycle_ended');
    update({ suppressions: reason === 'ended' ? [] : ['drawing-guess'] });
    await pass(env, 100);
    expect(commands).toEqual([]);
    expect(ready().some(message => message.ready === true)).toBe(false);
  });

  it.each(['open', 'reopened'])('leaves an %s chat closed when the user closes it during preparation', async start => {
    const { env, native, prepare, ready, commands, update } = start === 'open' ? desktopTutorial() : closedTutorial();
    let complete!: (result: { ready: boolean }) => void;
    native.prepareExpandedForTutorial.mockImplementationOnce(() => new Promise(resolve => { complete = resolve; }));
    prepare();
    await settle();
    if (start === 'reopened') {
      update({ visible: true, suppressions: [] });
      await pass(env, 50);
    }
    expect(native.prepareExpandedForTutorial).toHaveBeenCalledOnce();
    update({ visible: false, suppressions: ['user-closed'] });
    complete({ ready: true });
    await settle();
    expect(ready()).toMatchObject([{ ready: false }]);
    await pass(env, 200);
    expect(commands.map(command => command.kind)).toEqual(['acquire-lease', 'request-open', 'release-lease']);
  });

  it('does not reopen user-closed chat when another hint arrives during the tutorial', async () => {
    const { env, prepare, send, update, commands, host } = desktopTutorial();
    prepare();
    await settle();
    update({ visible: false, suppressions: ['user-closed'] });
    send('append_chat_message', 'one', false, { message: { id: 'after-close' } });
    env.runDueTimers();
    await settle();
    expect(host.appendMessage).toHaveBeenCalledOnce();
    expect(commands.map(command => command.kind)).toEqual(['acquire-lease', 'request-open']);
    env.advanceTimersByTime(15000);
    expect(commands.at(-1)?.kind).toBe('release-lease');
  });

  it('invalidates a pending preparation on replacement and releases the latest on navigation', async () => {
    const { env, native, prepare, send, commands, ready, dispatch } = desktopTutorial();
    let complete!: (result: { ready: boolean }) => void;
    native.prepareExpandedForTutorial.mockImplementationOnce(() => new Promise(resolve => { complete = resolve; }));
    prepare('one', true);
    await settle();
    send('tutorial_lifecycle_started', 'two');
    prepare('two');
    await settle();
    complete({ ready: true });
    send('tutorial_lifecycle_ended', 'one', true);
    send('restore_compact_chat', '', false, { requestId: 'prep-one', wasCollapsed: true });
    await settle();
    expect(ready()).toMatchObject([{ requestId: 'prep-two', ready: true }]);
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:prep-two' });
    dispatch({ type: 'pagehide' });
    env.advanceTimersByTime(31000);
    expect(commands.slice(-1)).toMatchObject([{ kind: 'release-lease', leaseId: 'tutorial:prep-two' }]);
    expect(commands.filter(command => command.kind === 'release-lease')).toHaveLength(2);
  });

  it.each(['rejected', 'timed-out', 'minimized'])('fails and releases on %s preparation', async (failure) => {
    const { env, native, prepare, ready, commands, update } = desktopTutorial();
    if (failure === 'rejected') native.prepareExpandedForTutorial.mockRejectedValueOnce(new Error('unavailable'));
    if (failure === 'timed-out') native.prepareExpandedForTutorial.mockImplementationOnce(() => new Promise(() => {}));
    if (failure === 'minimized') native.prepareExpandedForTutorial.mockImplementationOnce(async () => {
      update({ effectiveSurfaceMode: 'minimized' });
      return { ready: true };
    });
    prepare();
    await settle();
    env.advanceTimersByTime(31000);
    expect(ready()).toMatchObject([{ ready: false }]);
    expect(commands.slice(2)).toMatchObject([{ kind: 'release-lease', leaseId: 'tutorial:prep-one' }]);
  });

  function desktopClickGuide() {
    const desktop = desktopTutorial();
    const { env, host } = desktop;
    const setMode = vi.fn();
    Object.assign(host, {
      getState: () => ({ mounted: true, composerHidden: true, compactChatState: 'input' }),
      setChatSurfaceMode: setMode, setCompactChatState: vi.fn(), setAvatarToolMenuOpen: vi.fn(),
      deactivateAvatarTool: vi.fn(), setCompactHistoryOpen: vi.fn(), setCompactToolDrawerOpen: vi.fn(),
    });
    env.win.t = (key: string) => key;
    env.win.NekoClickGuide = {
      resolveTarget: () => null,
      waitUntil: async (predicate: () => boolean) => { expect(predicate()).toBeTruthy(); },
    };
    vm.runInContext(readFileSync(repoPath('static/tutorial/click-guide/home-steps.js'), 'utf8'), env.context);
    const guide = env.win.NekoClickGuide as {
      prepareChat(context: object): Promise<() => Promise<void>>;
      chatSteps(context: object): Array<{ id: string; enter(): Promise<void>; onAdvance(event: object): Promise<void> }>;
    };
    const context = { runId: 'click-one', signal: new AbortController().signal };
    return { ...desktop, guide, context, setMode };
  }

  it.each(['timeout', 'abort', 'release'])('bounds a pending click fold despite successful renewal (%s)', async end => {
    const { env, host, commands, guide } = desktopClickGuide();
    const api = env.win.appInterpage as InterpagePublicApi;
    const controller = new AbortController();
    const first = await api.prepareClickGuideChat('first', controller.signal);
    const fold = guide.chatSteps({ lease: first }).find(step => step.id === 'minimize')!;
    // The host applies the fold and continues to renew, but its grant reply is delayed.
    let deliver!: () => void;
    const held = new Promise<void>(resolve => { deliver = resolve; });
    const acquire = host.acquireLease;
    vi.spyOn(host, 'acquireLease').mockImplementationOnce(input => {
      const grant = acquire(input);
      return 'promise' in grant ? { ...grant, promise: held.then(() => grant.promise) } : grant;
    });
    env.advanceTimersByTime(14000);
    const failed = vi.fn();
    void fold.onAdvance({ by: 'target' }).catch(failed);
    env.advanceTimersByTime(1000);
    await settle();
    expect(commands.slice(2)).toMatchObject([
      { kind: 'acquire-lease', desiredPresentation: 'minimized' },
      { kind: 'renew-lease', leaseId: 'tutorial:first' },
    ]);
    if (end === 'timeout') {
      env.advanceTimersByTime(3499);
      await settle();
      expect(failed).not.toHaveBeenCalled();
      env.advanceTimersByTime(1);
    } else if (end === 'abort') controller.abort();
    else await first!.release();
    await settle();
    expect(failed).toHaveBeenCalledWith(expect.objectContaining({ message: 'native_chat_not_ready' }));
    expect(first!.lost.aborted).toBe(end === 'timeout');
    expect(commands.at(-1)).toMatchObject({ kind: 'release-lease', leaseId: 'tutorial:first' });

    const next = await api.prepareClickGuideChat('next', new AbortController().signal);
    deliver();
    await settle();
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toHaveLength(1);
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:next' });
    expect(next!.lost.aborted).toBe(false);
    await next!.release();
  });

  it('does not report click completion after two unconfirmed handoffs', async () => {
    const { env, guide, host, context } = desktopClickGuide();
    const restore = await guide.prepareChat(context);
    const release = vi.spyOn(host, 'releaseLease').mockImplementation(() => ({
      accepted: false, delegatedToHost: true, command: { kind: 'release-lease' },
      promise: new Promise(() => {}),
    }));
    const failed = expect(restore()).rejects.toThrow('native_chat_release_unconfirmed');
    env.advanceTimersByTime(1000);
    await settle();
    env.advanceTimersByTime(1000);
    await failed;
    env.advanceTimersByTime(31000);
    expect(release).toHaveBeenCalledTimes(2);
  });

  it('shares the lease with the click guide, including its fold demonstration and back navigation', async () => {
    const { host, commands, prepare, ready, send, guide, context, setMode } = desktopClickGuide();
    const restore = await guide.prepareChat(context);
    prepare('conflict');
    send('tutorial_lifecycle_ended', 'conflict');
    expect(ready()).toMatchObject([{ ready: false }]);
    const steps = guide.chatSteps(context);
    const minimize = steps.find(step => step.id === 'minimize')!;
    await minimize.onAdvance({ by: 'target' });
    expect(host.getChatSurfaceMode()).toBe('minimized');
    await minimize.enter();
    expect(host.getChatSurfaceMode()).toBe('compact');
    await minimize.onAdvance({ by: 'target' });
    await steps.find(step => step.id === 'restore')!.onAdvance({ by: 'target' });
    await restore();
    expect(setMode).not.toHaveBeenCalled();
    expect(commands.filter(cmd => cmd.kind === 'acquire-lease').map(cmd => cmd.desiredPresentation))
      .toEqual(['expanded', 'minimized', 'expanded', 'minimized']);
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toMatchObject([{ leaseId: 'tutorial:click-one' }]);
  });

  it('cancels a click guide during native preparation without touching the next run', async () => {
    const { env, native, prepare, ready, commands } = desktopTutorial();
    const api = env.win.appInterpage as InterpagePublicApi;
    const controller = new AbortController();
    native.prepareExpandedForTutorial.mockImplementationOnce(() => new Promise(() => {}));
    const pending = api.prepareClickGuideChat('click-cancel', controller.signal);
    await settle();
    controller.abort();
    await expect(pending).resolves.toBeNull();
    prepare();
    await settle();
    expect(ready()).toMatchObject([{ ready: true }]);
    await expect(api.prepareClickGuideChat('click-conflict', new AbortController().signal)).resolves.toBeNull();
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toMatchObject([{ leaseId: 'tutorial:click-cancel' }]);
    expect(commands.filter(cmd => cmd.kind === 'acquire-lease')).toHaveLength(2);
  });

  it.each(['none', 'replacement'])('drops a cancelled guide launch after loading under %s ownership', async owner => {
    let loaded!: () => void;
    const bundle = new Promise<void>(resolve => { loaded = resolve; });
    const { prepare, send, update, commands } = desktopTutorial('/chat', () => bundle);
    prepare();
    await settle();
    send('tutorial_lifecycle_ended');
    await settle();
    update({ activeGameRoute: null, ownerLease: owner === 'none' ? null
      : { owner: 'tutorial', leaseId: 'successor', desiredPresentation: 'expanded' } });
    loaded();
    await settle();
    expect(commands.map(command => command.kind)).toEqual(['acquire-lease', 'release-lease']);
  });

  it('keeps a merged user open independent of a cancelled tutorial', async () => {
    let loaded!: () => void;
    const bundle = new Promise<void>(resolve => { loaded = resolve; });
    const { prepare, send, commands, host } = desktopTutorial('/chat', () => bundle);
    prepare();
    await settle();
    const user = host.openWindow({ source: 'user' });
    send('tutorial_lifecycle_ended');
    loaded();
    await user;
    expect(commands.filter(command => command.kind === 'request-open')).toMatchObject([{ source: 'user' }]);
  });

  it('retries the exact lease once after a transport failure, sharing the result with click cleanup', async () => {
    const { env, host, commands } = desktopTutorial();
    const api = env.win.appInterpage as InterpagePublicApi;
    const lease = await api.prepareClickGuideChat('clicked', new AbortController().signal);
    const release = vi.spyOn(host, 'releaseLease').mockImplementationOnce(() => ({
      accepted: false, delegatedToHost: true, command: { kind: 'release-lease' },
      promise: Promise.reject(new Error('transport')),
    }));
    expect(await Promise.all([lease!.release(), lease!.release()])).toEqual([true, true]);
    expect(release.mock.calls).toEqual(Array(2).fill(['tutorial', { leaseId: 'tutorial:clicked' }]));
    expect(commands.at(-1)?.kind).toBe('release-lease');
  });

  it('stops retrying a failed release once another run owns the slot', async () => {
    const { env, host, prepare, send, ready } = desktopTutorial();
    let reject!: (result: { accepted: false }) => void;
    const release = vi.spyOn(host, 'releaseLease').mockImplementationOnce(() => ({
      accepted: false, delegatedToHost: true, command: { kind: 'release-lease' },
      promise: new Promise(resolve => { reject = resolve; }),
    }));
    prepare();
    await settle();
    send('tutorial_lifecycle_started', 'second');
    prepare('second');
    await settle();
    reject({ accepted: false });
    await settle();
    expect(release).toHaveBeenCalledOnce();
    expect(ready().at(-1)).toMatchObject({ ready: true, requestId: 'prep-second' });
    env.advanceTimersByTime(15000);
    await settle();
    expect(host.getShellState().ownerLease?.leaseId).toBe('tutorial:prep-second');
  });

  it.each([false, true])('handles a failed ready ACK with native relay accepted=%s', async nativeAccepted => {
    const { env, commands, prepare } = desktopTutorial();
    env.win.nekoTutorialOverlay = { relayToPet: () => nativeAccepted };
    vi.spyOn(env.bus, 'publish').mockImplementation((_topic, payload) =>
      (payload as Record<string, unknown>).action === 'yui_guide_compact_chat_ready'
        ? { ok: true, ack: Promise.resolve({ ok: false, reason: 'ipc-publish-failed' }) }
        : { ok: true });
    prepare();
    await settle();
    env.advanceTimersByTime(15000);
    await settle();
    expect(env.bus.publish).toHaveBeenCalledWith(
      'interpage',
      expect.objectContaining({ action: 'yui_guide_compact_chat_ready', requestId: 'prep-one' }),
      { targetScope: 'pet' },
    );
    expect(commands.at(-1)?.kind).toBe(nativeAccepted ? 'renew-lease' : 'release-lease');
  });

  it('ignores the first guide’s rejected ready ACK after its successor opens', async () => {
    const { env, commands, prepare, send } = desktopTutorial();
    let fail!: () => void;
    const ack = new Promise<{ ok: false }>(resolve => { fail = () => resolve({ ok: false }); });
    vi.spyOn(env.bus, 'publish').mockImplementation((_topic, payload) =>
      (payload as Record<string, unknown>).requestId === 'prep-one' ? { ok: true, ack } : { ok: true });
    prepare();
    await settle();
    send('tutorial_lifecycle_started', 'two');
    prepare('two');
    await settle();
    fail();
    await settle();
    env.advanceTimersByTime(15000);
    await settle();
    expect(commands.filter(cmd => cmd.kind === 'release-lease')).toMatchObject([{ leaseId: 'tutorial:prep-one' }]);
    expect(commands.at(-1)).toMatchObject({ kind: 'renew-lease', leaseId: 'tutorial:prep-two' });
  });

  it('accepts an explicitly acknowledged open once the native transition reaches compact', async () => {
    const { native, host, prepare, ready, update } = desktopTutorial();
    let finish!: () => void;
    native.prepareExpandedForTutorial.mockImplementationOnce(() => {
      update({ effectiveSurfaceMode: 'minimized' });
      return new Promise(resolve => {
        finish = () => {
          update({ effectiveSurfaceMode: 'compact' });
          resolve({ ready: true });
        };
      });
    });
    const open = vi.spyOn(host, 'openWindow');
    prepare();
    await settle();
    await expect(open.mock.results[0].value).resolves.toMatchObject({ opened: false, accepted: true });
    finish();
    await settle();
    expect(ready()).toMatchObject([{ ready: true }]);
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

  it('yui_guide_click_avatar_tool_button retries late mount and async enable with bounded timeout and MutationObserver cleanup', async () => {
    // Case 1A: button mounts several timer ticks AFTER openWindow resolves -> clicks once via stepped retry and cleans up.
    let clicksA = 0;
    let mountedA = false;
    let resolveOpenA!: (value: unknown) => void;
    const btnA = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksA += 1;
      },
    };
    const envA = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      initialNowMs: 100000,
      reactChatWindowHost: {
        openWindow() {
          return new Promise((resolve) => {
            resolveOpenA = resolve;
          });
        },
      },
      querySelector(selector) {
        if (mountedA && selector === '.compact-input-tool-item-avatar button') return btnA;
        return null;
      },
      querySelectorAll(selector) {
        if (mountedA && selector === '.compact-input-tool-item-avatar button') return [btnA];
        return [];
      },
    });
    vm.runInContext(chatCode, envA.context);
    envA.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envA.context);
    envA.flushTimers(1);

    const cmdA = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-late-mount-a',
      reason: 'late-mount-timer',
      timestamp: 900101,
    };
    envA.bus.emitIncoming('interpage', cmdA);
    resolveOpenA({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksA).toBe(0);
    expect(envA.activeObserverCount()).toBe(1);
    expect(envA.getWinListenerCount('react-chat-window:opened')).toBe(1);

    // Before the first 50ms retry delay elapses, no timer fires.
    expect(envA.advanceTimersByTime(49)).toBe(0);
    expect(clicksA).toBe(0);

    // Still unmounted across 2 retry ticks (100ms total) -> stays waiting without clicking.
    expect(envA.advanceTimersByTime(51)).toBe(2);
    expect(clicksA).toBe(0);
    expect(envA.activeObserverCount()).toBe(1);

    // Mounts before tick 3 (150ms): 49ms does not fire yet, then at 150ms clicks once and cleans up.
    mountedA = true;
    expect(envA.advanceTimersByTime(49)).toBe(0);
    expect(clicksA).toBe(0);
    expect(envA.advanceTimersByTime(1)).toBe(1);
    expect(clicksA).toBe(1);
    expect(envA.activeObserverCount()).toBe(0);
    expect(envA.getWinListenerCount('react-chat-window:opened')).toBe(0);

    // Duplicate after completion must not click again.
    (envA.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: cmdA,
    });
    expect(clicksA).toBe(1);

    // Case 1B: MutationObserver wakes immediately when disabled, hidden, and edit-mode clear asynchronously.
    let clicksB = 0;
    let resolveOpenB!: (value: unknown) => void;
    const btnB = {
      disabled: true,
      hidden: true,
      inEditMode: true,
      getAttribute(name: string) {
        if (name === 'aria-disabled') return this.disabled ? 'true' : null;
        return null;
      },
      closest(selector: string) {
        if (this.inEditMode && selector.includes('[data-hang-editing="true"]')) return {};
        if (this.hidden && selector.includes('[hidden]')) return {};
        return null;
      },
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksB += 1;
      },
    };
    const envB = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      initialNowMs: 200000,
      reactChatWindowHost: {
        openWindow() {
          return new Promise((resolve) => {
            resolveOpenB = resolve;
          });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnB;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnB];
        return [];
      },
    });
    vm.runInContext(chatCode, envB.context);
    envB.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envB.context);
    envB.flushTimers(1);

    envB.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-late-enable-b',
      reason: 'async-enable-observer',
      timestamp: 900102,
    });
    resolveOpenB({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksB).toBe(0);
    expect(envB.activeObserverCount()).toBe(1);

    // Clearing only disabled while still in edit mode and hidden must not click.
    btnB.disabled = false;
    envB.triggerMutations();
    expect(clicksB).toBe(0);

    // Exiting edit mode while still hidden must still not click (hidden guard verified in isolation).
    btnB.inEditMode = false;
    envB.triggerMutations();
    expect(clicksB).toBe(0);

    // Clearing hidden lets MutationObserver click immediately without waiting for timer ticks.
    btnB.hidden = false;
    envB.triggerMutations();
    expect(clicksB).toBe(1);
    expect(envB.activeObserverCount()).toBe(0);
    expect(envB.getWinListenerCount('react-chat-window:opened')).toBe(0);

    // Case 1C: Bounded retry cap and wall-clock deadline fail cleanly without hanging or marking completed.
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
      enableMutationObserver: true,
      initialNowMs: 300000,
      reactChatWindowHost: {
        openWindow() {
          return Promise.resolve({ opened: true });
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
    envC.flushTimers(5);

    const retryBoundCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-timeout-c',
      reason: 'retry-cap',
      timestamp: 900103,
    };
    envC.bus.emitIncoming('interpage', retryBoundCmd);
    await Promise.resolve();
    await Promise.resolve();
    expect(envC.activeObserverCount()).toBe(1);

    // Stepping through 1999ms fires 39 retries without prematurely terminating; 2000ms terminates cleanly.
    expect(envC.advanceTimersByTime(1999)).toBe(39);
    expect(clicksC).toBe(0);
    expect(envC.activeObserverCount()).toBe(1);
    expect(envC.activeTimerCount()).toBe(1);
    expect(envC.advanceTimersByTime(1)).toBe(1);
    expect(clicksC).toBe(0);
    expect(envC.activeObserverCount()).toBe(0);
    expect(envC.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envC.activeTimerCount()).toBe(0);

    // Background-tab stall past 2000ms deadline: even if button mounts before the delayed retry
    // callback fires, the deadline check runs BEFORE clicking and cleanly disposes the waiter.
    const wallClockCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-timeout-c',
      reason: 'deadline-cap',
      timestamp: 900104,
    };
    envC.bus.emitIncoming('interpage', wallClockCmd);
    await Promise.resolve();
    await Promise.resolve();
    expect(envC.activeObserverCount()).toBe(1);
    envC.advanceNow(30000);
    mountedC = true;
    expect(envC.runDueTimers()).toBe(1);
    expect(clicksC).toBe(0);
    expect(envC.activeObserverCount()).toBe(0);
    expect(envC.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envC.activeTimerCount()).toBe(0);

    // Neither timeout marked completed: replaying wallClockCmd while mounted clicks once.
    envC.bus.emitIncoming('interpage', wallClockCmd);
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksC).toBe(1);

    // First command also was not marked completed by its timeout.
    envC.bus.emitIncoming('interpage', retryBoundCmd);
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksC).toBe(2);
  });

  it('yui_guide_click_avatar_tool_button handles deferred opens, host-authoritative pending opens, and duplicate/supersede coalescing', async () => {
    // Case 2A: deferred model-manager-hidden -> react-chat-window:opened -> late enable -> clicks once and cleans up.
    let clicksA = 0;
    let openCallsA = 0;
    let resolveOpenA!: (value: unknown) => void;
    const btnA = {
      disabled: true,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksA += 1;
      },
    };
    const envA = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      initialNowMs: 400000,
      reactChatWindowHost: {
        openWindow() {
          openCallsA += 1;
          return new Promise((resolve) => {
            resolveOpenA = resolve;
          });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnA;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnA];
        return [];
      },
    });
    vm.runInContext(chatCode, envA.context);
    envA.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envA.context);
    envA.flushTimers(5);

    const deferredMmCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-mm',
      reason: 'mm-hidden',
      timestamp: 900201,
    };
    envA.bus.emitIncoming('interpage', deferredMmCmd);
    // Duplicate while opening coalesces onto the single openWindow call.
    (envA.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: deferredMmCmd,
    });
    expect(openCallsA).toBe(1);

    resolveOpenA({ opened: false, deferred: 'model-manager-hidden' });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksA).toBe(0);
    expect(envA.getWinListenerCount('react-chat-window:opened')).toBe(1);
    expect(envA.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(1);

    // react-chat-window:opened transitions into button-wait stage; enabling button clicks once.
    (envA.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'react-chat-window:opened' });
    expect(clicksA).toBe(0);
    expect(envA.activeObserverCount()).toBe(1);
    btnA.disabled = false;
    envA.triggerMutations();
    expect(clicksA).toBe(1);
    expect(envA.activeObserverCount()).toBe(0);
    expect(envA.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envA.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);

    // Extra opened event or duplicate command after completion causes 0 extra clicks.
    (envA.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'react-chat-window:opened' });
    envA.bus.emitIncoming('interpage', deferredMmCmd);
    expect(clicksA).toBe(1);

    // Case 2B: model-manager-hidden unhide when overlay was already visible (no react-chat-window:opened emitted) re-probes openWindow and clicks once.
    let clicksB = 0;
    let openCallsB = 0;
    const btnB = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksB += 1;
      },
    };
    const envB = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      reactChatWindowHost: {
        openWindow() {
          openCallsB += 1;
          if (openCallsB === 1) {
            return Promise.resolve({ opened: false, deferred: 'model-manager-hidden' });
          }
          return Promise.resolve({ opened: true });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnB;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnB];
        return [];
      },
    });
    vm.runInContext(chatCode, envB.context);
    envB.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envB.context);
    envB.flushTimers(5);

    envB.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-mm-unhide',
      reason: 'mm-unhide-visible-overlay',
      timestamp: 900202,
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksB).toBe(0);
    expect(openCallsB).toBe(1);

    (envB.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:main-ui-hidden-by-model-manager-changed',
      detail: { hidden: false },
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(openCallsB).toBe(2);
    expect(clicksB).toBe(1);
    expect(envB.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);
    expect(envB.getWinListenerCount('react-chat-window:opened')).toBe(0);

    // Also cover the pre-resolution race: hidden:false fires WHILE openWindow is still in flight
    // and openWindow subsequently resolves { opened: false, deferred: 'model-manager-hidden' }.
    let clicksB2 = 0;
    let openCallsB2 = 0;
    let resolveFirstB2!: (value: unknown) => void;
    const btnB2 = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksB2 += 1;
      },
    };
    const envB2 = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow() {
          openCallsB2 += 1;
          if (openCallsB2 === 1) {
            return new Promise((resolve) => {
              resolveFirstB2 = resolve;
            });
          }
          return Promise.resolve({ opened: true });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnB2;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnB2];
        return [];
      },
    });
    vm.runInContext(chatCode, envB2.context);
    envB2.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envB2.context);

    envB2.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-mm-unhide-race',
      reason: 'mm-unhide-while-opening',
      timestamp: 900212,
    });
    (envB2.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:main-ui-hidden-by-model-manager-changed',
      detail: { hidden: false },
    });
    resolveFirstB2({ opened: false, deferred: 'model-manager-hidden' });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    expect(openCallsB2).toBe(2);
    expect(clicksB2).toBe(1);
    expect(envB2.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);
    expect(envB2.getWinListenerCount('react-chat-window:opened')).toBe(0);

    // Case 2C: model-pending reveal via overlay.hidden=false + body.classList.add('react-chat-window-open') (no react-chat-window:opened).
    let clicksC = 0;
    const overlayC = { hidden: true };
    const btnC = {
      disabled: false,
      closest(selector: string) {
        if (overlayC.hidden && selector.includes('[hidden]')) return overlayC;
        return null;
      },
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksC += 1;
      },
    };
    const envC = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      getElementById(id) {
        if (id === 'react-chat-window-overlay') return overlayC;
        return null;
      },
      reactChatWindowHost: {
        openWindow() {
          return Promise.resolve({ opened: false, deferred: 'model-pending' });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnC;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnC];
        return [];
      },
    });
    vm.runInContext(chatCode, envC.context);
    envC.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envC.context);
    envC.flushTimers(5);

    envC.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-model-pending',
      reason: 'model-pending-reveal',
      timestamp: 900203,
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksC).toBe(0);
    expect(envC.activeObserverCount()).toBe(1);

    overlayC.hidden = false;
    (envC.doc.body as { classList: { add: (token: string) => void } }).classList.add('react-chat-window-open');
    envC.triggerMutations();
    expect(clicksC).toBe(1);
    expect(envC.activeObserverCount()).toBe(0);
    expect(envC.getWinListenerCount('react-chat-window:opened')).toBe(0);

    // Case 2D: Deferred timeout removes listeners so late react-chat-window:opened causes 0 clicks.
    let clicksD = 0;
    const btnD = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksD += 1;
      },
    };
    const envD = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      initialNowMs: 500000,
      reactChatWindowHost: {
        openWindow() {
          return Promise.resolve({ opened: false, deferred: 'model-manager-hidden' });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnD;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnD];
        return [];
      },
    });
    vm.runInContext(chatCode, envD.context);
    envD.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envD.context);
    envD.flushTimers(5);

    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-timeout',
      reason: 'deferred-timeout',
      timestamp: 900204,
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(1);
    // 10s deferred timeout must NOT fire prematurely before 10000ms elapse.
    expect(envD.advanceTimersByTime(9999)).toBe(0);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(1);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(1);
    expect(envD.advanceTimersByTime(1)).toBe(1);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);
    (envD.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'react-chat-window:opened' });
    expect(clicksD).toBe(0);

    // Overdue react-chat-window:opened after 10s stall (before deferred timer ran) must dispose without clicking.
    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-timeout',
      reason: 'deferred-stalled-opened',
      timestamp: 900213,
    });
    await Promise.resolve();
    await Promise.resolve();
    envD.advanceNow(10001);
    (envD.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'react-chat-window:opened' });
    expect(clicksD).toBe(0);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);
    expect(envD.activeTimerCount()).toBe(0);

    // Repeated hidden:false while still deferred is strictly bounded by reopen cap and leaves zero leaked listeners.
    let reopenCallsD = 0;
    envD.win.reactChatWindowHost = {
      openWindow() {
        reopenCallsD += 1;
        return Promise.resolve({ opened: false, deferred: 'model-manager-hidden' });
      },
    };
    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-timeout',
      reason: 'reopen-cap',
      timestamp: 900214,
    });
    await Promise.resolve();
    await Promise.resolve();
    for (let i = 0; i < 8; i += 1) {
      (envD.win.dispatchEvent as (evt: unknown) => boolean)({
        type: 'neko:main-ui-hidden-by-model-manager-changed',
        detail: { hidden: false },
      });
      await Promise.resolve();
      await Promise.resolve();
    }
    expect(reopenCallsD).toBe(5);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);

    // Hung openWindow promise respects the 30s cold-start timeout without firing early or leaking listeners.
    let resolveHungD!: (value: unknown) => void;
    envD.win.reactChatWindowHost = {
      openWindow() {
        return new Promise((resolve) => {
          resolveHungD = resolve;
        });
      },
    };
    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-timeout',
      reason: 'hung-open-promise',
      timestamp: 900215,
    });
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(1);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(1);
    expect(envD.advanceTimersByTime(29999)).toBe(0);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(1);
    expect(envD.advanceTimersByTime(1)).toBe(1);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);
    resolveHungD({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksD).toBe(0);

    // Overdue openWindow resolution after 30s stall (before timer ran) also disposes without clicking.
    let resolveOverdueD!: (value: unknown) => void;
    envD.win.reactChatWindowHost = {
      openWindow() {
        return new Promise((resolve) => {
          resolveOverdueD = resolve;
        });
      },
    };
    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-timeout',
      reason: 'overdue-open-promise',
      timestamp: 900216,
    });
    envD.advanceNow(30001);
    resolveOverdueD({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksD).toBe(0);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);
    expect(envD.activeTimerCount()).toBe(0);

    // Slow cold-start bootPromise (12s, past 10s deferred cap but within 30s open cap) still succeeds and clicks once.
    let resolveSlowBootD!: (value: unknown) => void;
    envD.win.reactChatWindowHost = {
      openWindow() {
        return new Promise((resolve) => {
          resolveSlowBootD = resolve;
        });
      },
    };
    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-timeout',
      reason: 'slow-cold-start-boot',
      timestamp: 900217,
    });
    expect(envD.advanceTimersByTime(12000)).toBe(0);
    resolveSlowBootD({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksD).toBe(1);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);
    // Drain the 5s dedup-TTL timer cleanly before the next subcase.
    expect(envD.advanceTimersByTime(5000)).toBe(1);
    expect(envD.activeTimerCount()).toBe(0);

    // Cold-start 12s -> deferred (fresh 10s deferred cap) -> reopen probe at +6s strictly inherits remaining 4s cap.
    const slowDeferredResolversD: Array<(value: unknown) => void> = [];
    envD.win.reactChatWindowHost = {
      openWindow() {
        return new Promise((resolve) => {
          slowDeferredResolversD.push(resolve);
        });
      },
    };
    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-deferred-timeout',
      reason: 'slow-boot-then-deferred-reopen',
      timestamp: 900218,
    });
    expect(envD.advanceTimersByTime(12000)).toBe(0);
    slowDeferredResolversD[0]({ opened: false, deferred: 'model-manager-hidden' });
    await Promise.resolve();
    await Promise.resolve();
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(1);
    // 6s into the 10s deferred window, unhide triggers a hung reopen probe: must still expire at +4s (not +30s).
    expect(envD.advanceTimersByTime(6000)).toBe(0);
    (envD.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:main-ui-hidden-by-model-manager-changed',
      detail: { hidden: false },
    });
    expect(slowDeferredResolversD.length).toBe(2);
    expect(envD.advanceTimersByTime(3999)).toBe(0);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(1);
    expect(envD.advanceTimersByTime(1)).toBe(1);
    expect(envD.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envD.getWinListenerCount('neko:main-ui-hidden-by-model-manager-changed')).toBe(0);
    expect(envD.activeTimerCount()).toBe(0);
    slowDeferredResolversD[1]({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksD).toBe(1);

    // Case 2E: Host-authoritative delegatedToHost+accepted waits for react-chat-window:opened (coalescing duplicates),
    // catches pre-resolution opened events, and rejects accepted:false cleanly.
    let clicksE = 0;
    let openCallsE = 0;
    let resolveOpenE!: (value: unknown) => void;
    const btnE = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksE += 1;
      },
    };
    const envE = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      reactChatWindowHost: {
        openWindow() {
          openCallsE += 1;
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
    envE.flushTimers(5);

    const hostPendingCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-host-auth',
      reason: 'host-pending',
      timestamp: 900205,
    };
    envE.bus.emitIncoming('interpage', hostPendingCmd);
    resolveOpenE({ opened: false, delegatedToHost: true, accepted: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksE).toBe(0);
    expect(openCallsE).toBe(1);
    expect(envE.getWinListenerCount('react-chat-window:opened')).toBe(1);

    // Duplicate while waiting-for-host-open coalesces without re-calling openWindow or duplicating listener.
    (envE.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: hostPendingCmd,
    });
    expect(openCallsE).toBe(1);
    expect(envE.getWinListenerCount('react-chat-window:opened')).toBe(1);

    (envE.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'react-chat-window:opened' });
    expect(clicksE).toBe(1);
    expect(envE.getWinListenerCount('react-chat-window:opened')).toBe(0);

    // Early react-chat-window:opened arriving BEFORE openWindow promise resolves must not be missed.
    const hostEarlyEventCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-host-auth',
      reason: 'host-early-opened',
      timestamp: 900206,
    };
    envE.bus.emitIncoming('interpage', hostEarlyEventCmd);
    (envE.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'react-chat-window:opened' });
    resolveOpenE({ opened: false, delegatedToHost: true, accepted: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksE).toBe(2);
    expect(envE.getWinListenerCount('react-chat-window:opened')).toBe(0);

    // accepted:false is a hard failure: 0 clicks and zero leaked listeners/observers.
    envE.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-host-auth',
      reason: 'host-rejected',
      timestamp: 900207,
    });
    resolveOpenE({ opened: false, delegatedToHost: true, accepted: false });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksE).toBe(2);
    expect(envE.getWinListenerCount('react-chat-window:opened')).toBe(0);
    expect(envE.activeObserverCount()).toBe(0);
    (envE.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'react-chat-window:opened' });
    expect(clicksE).toBe(2);

    // waiting-for-host-open DOM reveal fallback: when overlay.hidden was already false
    // (so emitOpenedTransitionOnce does not emit react-chat-window:opened), adding
    // react-chat-window-open on document.body wakes the observer, clicks once, and cleans up.
    const overlayE = { hidden: false };
    envE.doc.getElementById = (id: string) => (id === 'react-chat-window-overlay' ? overlayE : null);
    envE.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-host-auth',
      reason: 'host-dom-reveal-fallback',
      timestamp: 900208,
    });
    resolveOpenE({ opened: false, delegatedToHost: true, accepted: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksE).toBe(2);
    expect(envE.activeObserverCount()).toBe(1);
    // Unrelated body class mutation without react-chat-window-open must not wake prematurely.
    (envE.doc.body as { classList: { add: (token: string) => void } }).classList.add('unrelated-host-class');
    envE.triggerMutations();
    expect(clicksE).toBe(2);
    expect(envE.activeObserverCount()).toBe(1);
    // Authoritative reconcile adding react-chat-window-open completes the click cleanly.
    (envE.doc.body as { classList: { add: (token: string) => void } }).classList.add('react-chat-window-open');
    envE.triggerMutations();
    expect(clicksE).toBe(3);
    expect(envE.activeObserverCount()).toBe(0);
    expect(envE.getWinListenerCount('react-chat-window:opened')).toBe(0);

    // Case 2F: Replay during waiting-for-deferred-open cleans up prior listener (no double click on later opened),
    // duplicate during waiting-for-button coalesces onto single observer, and newer command supersedes older pending command.
    let clicksF = 0;
    let mountedF = false;
    let openCallsF = 0;
    const resolversF: Array<(value: unknown) => void> = [];
    const btnF = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksF += 1;
      },
    };
    const envF = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      reactChatWindowHost: {
        openWindow() {
          openCallsF += 1;
          return new Promise((resolve) => {
            resolversF.push(resolve);
          });
        },
      },
      querySelector(selector) {
        if (mountedF && selector === '.compact-input-tool-item-avatar button') return btnF;
        return null;
      },
      querySelectorAll(selector) {
        if (mountedF && selector === '.compact-input-tool-item-avatar button') return [btnF];
        return [];
      },
    });
    vm.runInContext(chatCode, envF.context);
    envF.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envF.context);
    envF.flushTimers(5);

    const replayDeferredCmd = {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-coalesce-f',
      reason: 'deferred-replay',
      timestamp: 900208,
    };
    envF.bus.emitIncoming('interpage', replayDeferredCmd);
    resolversF[0]({ opened: false, deferred: 'model-manager-hidden' });
    await Promise.resolve();
    await Promise.resolve();
    expect(envF.getWinListenerCount('react-chat-window:opened')).toBe(1);

    // Replay same command during waiting-for-deferred-open cancels old deferred waiter and re-probes once.
    (envF.win.dispatchEvent as (evt: unknown) => boolean)({
      type: 'neko:tutorial-overlay-relay',
      detail: replayDeferredCmd,
    });
    expect(openCallsF).toBe(2);
    expect(envF.getWinListenerCount('react-chat-window:opened')).toBe(1);
    resolversF[1]({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    // Now in waiting-for-button with 1 observer; duplicate while unmounted coalesces without extra openWindow/observer.
    expect(clicksF).toBe(0);
    expect(envF.activeObserverCount()).toBe(1);
    envF.bus.emitIncoming('interpage', replayDeferredCmd);
    expect(openCallsF).toBe(2);
    expect(envF.activeObserverCount()).toBe(1);

    mountedF = true;
    envF.triggerMutations();
    expect(clicksF).toBe(1);
    expect(envF.activeObserverCount()).toBe(0);
    expect(envF.getWinListenerCount('react-chat-window:opened')).toBe(0);
    // Late react-chat-window:opened from deferred phase must not double-click.
    (envF.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'react-chat-window:opened' });
    expect(clicksF).toBe(1);

    // Newer distinct command supersedes older pending command so only 1 click executes total.
    mountedF = false;
    envF.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-coalesce-f',
      reason: 'older-cmd',
      timestamp: 900209,
    });
    envF.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-coalesce-f',
      reason: 'newer-cmd',
      timestamp: 900210,
    });
    mountedF = true;
    resolversF[2]({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksF).toBe(1);
    resolversF[3]({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksF).toBe(2);
  });

  it('yui_guide_click_avatar_tool_button protects cold-start /chat epoch 0 -> 1 while cancelling superseded, ended, and pagehide clicks', async () => {
    // Case 3A: Cold-start /chat queues click at epoch 0 -> lifecycle_started(run-1) bumps 0 -> 1 -> click + late mount still succeed.
    let clicksA = 0;
    let mountedA = false;
    let resolveOpenA!: (value: unknown) => void;
    const btnA = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksA += 1;
      },
    };
    const envA = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      reactChatWindowHost: {
        openWindow() {
          return new Promise((resolve) => {
            resolveOpenA = resolve;
          });
        },
      },
      querySelector(selector) {
        if (mountedA && selector === '.compact-input-tool-item-avatar button') return btnA;
        return null;
      },
      querySelectorAll(selector) {
        if (mountedA && selector === '.compact-input-tool-item-avatar button') return [btnA];
        return [];
      },
    });
    vm.runInContext(chatCode, envA.context);
    envA.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envA.context);
    envA.flushTimers(5);

    envA.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-cold-1',
      reason: 'cold-start-queued',
      timestamp: 900301,
    });
    envA.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-cold-1',
      timestamp: 900302,
    });
    resolveOpenA({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksA).toBe(0);
    expect(envA.activeObserverCount()).toBe(1);
    mountedA = true;
    envA.triggerMutations();
    expect(clicksA).toBe(1);
    expect(envA.activeObserverCount()).toBe(0);

    // Case 3B: Cold-start unbound start (0 -> 1) then canonical lifecycle_started(run-bind) (1 -> 2) preserves matching queued click.
    let clicksB = 0;
    let resolveOpenB!: (value: unknown) => void;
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
        if (selector === '.compact-input-tool-item-avatar button') return btnB;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnB];
        return [];
      },
    });
    vm.runInContext(chatCode, envB.context);
    envB.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envB.context);

    envB.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-cold-bind',
      reason: 'cold-start-canonical-bind',
      timestamp: 900303,
    });
    envB.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      timestamp: 900304,
    });
    envB.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-cold-bind',
      timestamp: 900305,
    });
    resolveOpenB({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksB).toBe(1);

    // Case 3C: Cold-start queued click for run-old MUST be cancelled when lifecycle_started(run-new) arrives.
    let clicksC = 0;
    let resolveOpenC!: (value: unknown) => void;
    const btnC = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksC += 1;
      },
    };
    const envC = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      reactChatWindowHost: {
        openWindow() {
          return new Promise((resolve) => {
            resolveOpenC = resolve;
          });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnC;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnC];
        return [];
      },
    });
    vm.runInContext(chatCode, envC.context);
    envC.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envC.context);

    envC.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-old',
      reason: 'stale-cold-click',
      timestamp: 900306,
    });
    envC.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-new',
      timestamp: 900307,
    });
    expect(envC.getWinListenerCount('react-chat-window:opened')).toBe(0);
    resolveOpenC({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksC).toBe(0);

    // Case 3D: Click queued during run-1 MUST be cancelled when run-2 starts directly (without lifecycle_ended).
    let clicksD = 0;
    let resolveOpenD!: (value: unknown) => void;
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
          return new Promise((resolve) => {
            resolveOpenD = resolve;
          });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnD;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnD];
        return [];
      },
    });
    vm.runInContext(chatCode, envD.context);
    envD.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envD.context);

    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-1',
      timestamp: 900308,
    });
    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-1',
      reason: 'superseded-run',
      timestamp: 900309,
    });
    envD.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-2',
      timestamp: 900310,
    });
    resolveOpenD({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksD).toBe(0);

    // Case 3E: Cold-start click queued at epoch 0, closed via lifecycle_ended, then immediately restarted -> MUST stay cancelled.
    let clicksE = 0;
    let resolveOpenE!: (value: unknown) => void;
    const btnE = {
      disabled: false,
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

    envE.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-close-1',
      reason: 'ended-then-restarted',
      timestamp: 900311,
    });
    envE.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_ended',
      tutorialRunId: 'run-close-1',
      reason: 'skip',
      timestamp: 900312,
    });
    envE.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-close-2',
      timestamp: 900313,
    });
    resolveOpenE({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksE).toBe(0);

    // Case 3F: Anonymous cold-start click survives 0 -> 1 (run-1) but is cancelled when superseded by run-2 (1 -> 2).
    let clicksF = 0;
    let resolveOpenF!: (value: unknown) => void;
    const btnF = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksF += 1;
      },
    };
    const envF = createInterpageSandbox({
      pathname: '/chat',
      reactChatWindowHost: {
        openWindow() {
          return new Promise((resolve) => {
            resolveOpenF = resolve;
          });
        },
      },
      querySelector(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return btnF;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '.compact-input-tool-item-avatar button') return [btnF];
        return [];
      },
    });
    vm.runInContext(chatCode, envF.context);
    envF.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envF.context);

    envF.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      reason: 'anonymous-cold-click',
      timestamp: 900314,
    });
    envF.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-anon-1',
      timestamp: 900315,
    });
    envF.bus.emitIncoming('interpage', {
      action: 'yui_guide_tutorial_lifecycle_started',
      tutorialRunId: 'run-anon-2',
      timestamp: 900316,
    });
    resolveOpenF({ opened: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(clicksF).toBe(0);

    // Case 3G: pagehide tears down active button-waiter observer/listeners and cancels pending click.
    let clicksG = 0;
    let mountedG = false;
    const btnG = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicksG += 1;
      },
    };
    const envG = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      reactChatWindowHost: {
        openWindow() {
          return Promise.resolve({ opened: true });
        },
      },
      querySelector(selector) {
        if (mountedG && selector === '.compact-input-tool-item-avatar button') return btnG;
        return null;
      },
      querySelectorAll(selector) {
        if (mountedG && selector === '.compact-input-tool-item-avatar button') return [btnG];
        return [];
      },
    });
    vm.runInContext(chatCode, envG.context);
    envG.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, envG.context);
    envG.flushTimers(5);

    envG.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-pagehide',
      reason: 'cancel-on-pagehide',
      timestamp: 900317,
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(envG.activeObserverCount()).toBe(1);
    expect(envG.getWinListenerCount('react-chat-window:opened')).toBe(1);

    (envG.win.dispatchEvent as (evt: unknown) => boolean)({ type: 'pagehide' });
    expect(envG.activeObserverCount()).toBe(0);
    expect(envG.getWinListenerCount('react-chat-window:opened')).toBe(0);
    mountedG = true;
    envG.flushTimers(5);
    expect(clicksG).toBe(0);
  });

  it('yui_guide_click_avatar_tool_button invokes late-installed reactChatWindowHost.openWindow during bounded retry', async () => {
    let clicks = 0;
    let mounted = false;
    const openCalls: unknown[] = [];
    const btn = {
      disabled: false,
      getBoundingClientRect: () => ({ left: 10, top: 10, right: 42, bottom: 42, width: 32, height: 32 }),
      click() {
        clicks += 1;
      },
    };
    const env = createInterpageSandbox({
      pathname: '/chat',
      enableMutationObserver: true,
      initialNowMs: 600000,
      querySelector(selector) {
        if (mounted && selector === '.compact-input-tool-item-avatar button') return btn;
        return null;
      },
      querySelectorAll(selector) {
        if (mounted && selector === '.compact-input-tool-item-avatar button') return [btn];
        return [];
      },
    });
    vm.runInContext(chatCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);
    env.flushTimers(5);

    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-late-host',
      reason: 'host-not-installed-yet',
      timestamp: 900401,
    });
    expect(clicks).toBe(0);
    expect(openCalls).toEqual([]);

    env.win.reactChatWindowHost = {
      openWindow(opts?: unknown) {
        openCalls.push(opts);
        mounted = true;
        return Promise.resolve({ opened: true });
      },
    };
    // Retry delay is 50ms: must not invoke late host before 50ms elapse.
    expect(env.advanceTimersByTime(49)).toBe(0);
    expect(openCalls).toEqual([]);
    expect(env.advanceTimersByTime(1)).toBe(1);
    await Promise.resolve();
    await Promise.resolve();
    expect(openCalls).toEqual([{ source: 'tutorial' }]);
    expect(clicks).toBe(1);
    expect(env.activeObserverCount()).toBe(0);

    // Expire the first command's 5s dedup-TTL timer cleanly before testing the stalled-deadline subcase.
    expect(env.advanceTimersByTime(5000)).toBe(1);
    expect(env.activeTimerCount()).toBe(0);

    // Late host installed only AFTER the 2s deadline must NOT be opened when the stalled retry runs.
    env.win.reactChatWindowHost = null;
    mounted = false;
    env.bus.emitIncoming('interpage', {
      action: 'yui_guide_click_avatar_tool_button',
      tutorialRunId: 'run-late-host',
      reason: 'host-after-deadline',
      timestamp: 900402,
    });
    expect(env.activeObserverCount()).toBe(1);
    env.advanceNow(30000);
    env.win.reactChatWindowHost = {
      openWindow(opts?: unknown) {
        openCalls.push(opts);
        mounted = true;
        return Promise.resolve({ opened: true });
      },
    };
    expect(env.runDueTimers()).toBe(1);
    await Promise.resolve();
    await Promise.resolve();
    expect(openCalls).toEqual([{ source: 'tutorial' }]);
    expect(clicks).toBe(1);
    expect(env.activeObserverCount()).toBe(0);
    expect(env.activeTimerCount()).toBe(0);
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

  it('Issue #4960 Item 3: PNGTuber hot reload passes resultTarget and returns early on stale without catch rollback or overwriting winner', async () => {
    const containers = new Map<string, Record<string, any>>();
    for (const id of ['live2d-container', 'vrm-container', 'mmd-container', 'pngtuber-container']) {
      containers.set(id, {
        id,
        style: {
          display: id === 'vrm-container' ? 'block' : 'none',
          visibility: 'visible',
          pointerEvents: '',
          removeProperty() {},
          setProperty() {},
        },
        classList: { add() {}, remove() {}, contains: () => false },
        querySelector: () => null,
      });
    }
    const env = createInterpageSandbox({
      pathname: '/',
      getElementById: (id) => containers.get(id) ?? null,
    });
    vm.runInContext(petCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    const toasts: string[] = [];
    const unmountCalls: Array<{ kind: string; reason: string }> = [];
    let hostToken = 10;
    env.win.showStatusToast = (msg: string) => {
      toasts.push(String(msg));
    };
    env.win.appState = { isSwitchingCatgirl: false, _switchAttemptCounter: 1 };
    env.win.lanlan_config = {
      lanlan_name: 'Neko',
      model_type: 'vrm',
      live3d_sub_type: '',
      pngtuber: { idle_image: '/existing.png' },
    };
    env.win.vrmModel = '/user_vrm/winner.vrm';
    env.win.AvatarRuntimeHost = {
      getSwitchToken: () => hostToken,
      unmountOthers(kind: string, reason: string) {
        unmountCalls.push({ kind, reason });
        return { stale: false };
      },
    };

    let receivedResultTarget: Record<string, unknown> | null = null;
    let receivedPrevVrmConfig: Record<string, unknown> | null = null;
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      receivedResultTarget = opts?.resultTarget ?? null;
      receivedPrevVrmConfig = opts?.prevVrmConfig ?? null;
      // Simulate a competing switch to MMD winning while PNGTuber load was in flight.
      hostToken += 1;
      (env.win.lanlan_config as Record<string, unknown>).model_type = 'live3d';
      (env.win.lanlan_config as Record<string, unknown>).live3d_sub_type = 'mmd';
      if (opts?.resultTarget) {
        opts.resultTarget.stale = true;
        opts.resultTarget.mounted = false;
        opts.resultTarget.reason = 'stale';
      }
      return null;
    };
    env.win.fetch = async () => ({
      ok: true,
      json: async () => ({
        success: true,
        model_type: 'pngtuber',
        model_path: '/stale.png',
        pngtuber: { idle_image: '/stale.png' },
      }),
    });
    env.context.fetch = env.win.fetch;

    const api = env.win.appInterpage as {
      handleModelReload: (name?: string, opts?: Record<string, unknown>) => Promise<unknown>;
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect(receivedResultTarget).not.toBeNull();
    expect(receivedPrevVrmConfig).toEqual({
      modelType: 'vrm',
      live3dSubType: '',
      vrmModel: '/user_vrm/winner.vrm',
    });
    expect((env.win.lanlan_config as Record<string, unknown>).model_type).toBe('live3d');
    expect((env.win.lanlan_config as Record<string, unknown>).live3d_sub_type).toBe('mmd');
    expect((env.win.lanlan_config as Record<string, any>).pngtuber.idle_image).toBe('/existing.png');
    expect(unmountCalls).toEqual([]);
    expect(toasts).toEqual([]);

    // Non-stale load-failed MUST still throw into catch rollback and show failure toast.
    (env.win.lanlan_config as Record<string, unknown>).model_type = 'live2d';
    (env.win.lanlan_config as Record<string, unknown>).live3d_sub_type = '';
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      if (opts?.resultTarget) {
        opts.resultTarget.stale = false;
        opts.resultTarget.mounted = false;
        opts.resultTarget.reason = 'load-failed';
      }
      return null;
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect((env.win.lanlan_config as Record<string, unknown>).model_type).toBe('live2d');
    expect(toasts.length).toBe(1);

    // Healthy PNGTuber reload commits config, calls AvatarRuntimeHost.unmountOthers('pngtuber'), and shows success toast.
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      if (opts?.resultTarget) {
        opts.resultTarget.stale = false;
        opts.resultTarget.mounted = true;
      }
      return {};
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(true);
    expect((env.win.lanlan_config as Record<string, unknown>).model_type).toBe('pngtuber');
    expect((env.win.lanlan_config as Record<string, any>).pngtuber.idle_image).toBe('/stale.png');
    expect(unmountCalls).toEqual([{ kind: 'pngtuber', reason: 'switch' }]);
    expect(toasts.length).toBe(2);
  });

  it('Review regressions (#1283 #4 + #1285 #2A/#2B): PNGTuber hot reload guards settle-microtask TOCTOU, async unmountOthers stale, and aborted rollback', async () => {
    const containers = new Map<string, Record<string, any>>();
    for (const id of ['live2d-container', 'vrm-container', 'mmd-container', 'pngtuber-container']) {
      containers.set(id, {
        id,
        style: {
          display: id === 'vrm-container' ? 'block' : 'none',
          visibility: 'visible',
          pointerEvents: '',
          removeProperty() {},
          setProperty() {},
        },
        classList: { add() {}, remove() {}, contains: () => false },
        querySelector: () => null,
      });
    }
    const env = createInterpageSandbox({
      pathname: '/',
      getElementById: (id) => containers.get(id) ?? null,
    });
    vm.runInContext(petCode, env.context);
    env.doc.currentScript = { dataset: { initDomain: 'interpage' } };
    vm.runInContext(initCode, env.context);

    const toasts: string[] = [];
    let hostToken = 1;
    let activeHostKind = 'vrm';
    let vrmUnmounts = 0;
    let unmountBehavior: 'sync' | 'stale-async' = 'sync';
    env.win.showStatusToast = (msg: string) => {
      toasts.push(String(msg));
    };
    env.win.appState = { isSwitchingCatgirl: false, _switchAttemptCounter: 1 };
    env.win.lanlan_config = {
      lanlan_name: 'Neko',
      model_type: 'vrm',
      live3d_sub_type: '',
      pngtuber: { idle_image: '/keep.png' },
    };
    env.win.vrmModel = '/user_vrm/winner.vrm';
    env.win.AvatarRuntimeHost = {
      getSwitchToken: () => hostToken,
      getActiveKind: () => activeHostKind,
      unmountOthers() {
        if (unmountBehavior === 'stale-async') {
          hostToken += 1;
          activeHostKind = 'vrm';
          return Promise.resolve({ stale: true });
        }
        vrmUnmounts += 1;
        return { stale: false };
      },
    };
    env.win.fetch = async () => ({
      ok: true,
      json: async () => ({
        success: true,
        model_type: 'pngtuber',
        model_path: '/stale_png.png',
        pngtuber: { idle_image: '/stale_png.png' },
      }),
    });
    env.context.fetch = env.win.fetch;

    const api = env.win.appInterpage as {
      handleModelReload: (name?: string, opts?: Record<string, unknown>) => Promise<unknown>;
    };

    // (1) Settle-microtask TOCTOU: competing VRM wins after loadPNGTuberAvatar sets mounted=true, stale=false
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      activeHostKind = 'pngtuber';
      hostToken += 1;
      if (opts?.resultTarget) {
        opts.resultTarget.mounted = true;
        opts.resultTarget.stale = false;
      }
      // Competing VRM wins synchronously before caller resumes
      activeHostKind = 'vrm';
      hostToken += 1;
      (env.win.lanlan_config as Record<string, unknown>).model_type = 'vrm';
      return {};
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect(vrmUnmounts).toBe(0);
    expect((env.win.lanlan_config as Record<string, unknown>).model_type).toBe('vrm');
    expect(env.win.vrmModel).toBe('/user_vrm/winner.vrm');
    expect((env.win.lanlan_config as Record<string, any>).pngtuber.idle_image).toBe('/keep.png');

    // (2) Async unmountOthers stale must NOT pollute lanlan_config.pngtuber or clear vrmModel
    unmountBehavior = 'stale-async';
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      activeHostKind = 'pngtuber';
      hostToken += 1;
      if (opts?.resultTarget) {
        opts.resultTarget.mounted = true;
        opts.resultTarget.stale = false;
      }
      return {};
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect((env.win.lanlan_config as Record<string, any>).pngtuber.idle_image).toBe('/keep.png');
    expect(env.win.vrmModel).toBe('/user_vrm/winner.vrm');

    // (3) aborted:true restores oldModelType instead of leaving model_type corrupted as 'pngtuber'
    unmountBehavior = 'sync';
    activeHostKind = 'live2d';
    (env.win.lanlan_config as Record<string, unknown>).model_type = 'live2d';
    (env.win.lanlan_config as Record<string, unknown>).live3d_sub_type = '';
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      if (opts?.resultTarget) {
        opts.resultTarget.aborted = true;
        opts.resultTarget.mounted = false;
        opts.resultTarget.reason = 'model-manager-type-mismatch';
      }
      return {};
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect((env.win.lanlan_config as Record<string, unknown>).model_type).toBe('live2d');
    expect(toasts).toEqual([]);

    // (4) #1296 Scenario A: Competing async host.activate({ kind: 'vrm' }) leaves activeKind=null and latestRequestedKind='vrm'
    let latestRequestedHostKind: string | null = 'vrm';
    let hasPngAdapter = true;
    let pngResumeCalls = 0;
    env.win.AvatarRuntimeHost = {
      getSwitchToken: () => hostToken,
      getActiveKind: () => activeHostKind,
      getLatestRequestedKind: () => latestRequestedHostKind,
      hasAdapter: (k: string) => (k === 'pngtuber' ? hasPngAdapter : true),
      getAdapter: (k: string) => (k === 'pngtuber' ? { resumeRendering() { pngResumeCalls += 1; } } : null),
      unmountOthers() {
        vrmUnmounts += 1;
        return { stale: false };
      },
    };
    (env.win.lanlan_config as Record<string, unknown>).model_type = 'vrm';
    (env.win.lanlan_config as Record<string, any>).pngtuber = { idle_image: '/keep.png' };
    env.win.vrmModel = '/user_vrm/winner.vrm';
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      activeHostKind = 'pngtuber';
      latestRequestedHostKind = 'pngtuber';
      hostToken += 1;
      if (opts?.resultTarget) {
        opts.resultTarget.mounted = true;
        opts.resultTarget.stale = false;
        opts.resultTarget.hostToken = hostToken;
      }
      // Simulate real async host.activate({ kind: 'vrm' }): clears activeKind to null, advances switchToken & latestRequestedKind
      activeHostKind = null as unknown as string;
      latestRequestedHostKind = 'vrm';
      hostToken += 1;
      (env.win.lanlan_config as Record<string, unknown>).model_type = 'vrm';
      return {};
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect(vrmUnmounts).toBe(0);
    expect(pngResumeCalls).toBe(0);
    expect((env.win.lanlan_config as Record<string, unknown>).model_type).toBe('vrm');
    expect((env.win.lanlan_config as Record<string, any>).pngtuber.idle_image).toBe('/keep.png');
    expect(env.win.vrmModel).toBe('/user_vrm/winner.vrm');

    // (5) #1296 Scenario B: Same-kind newer PNGTuber B advances hostToken during settle window -> stale A must NOT overwrite B
    activeHostKind = 'pngtuber';
    latestRequestedHostKind = 'pngtuber';
    hasPngAdapter = true;
    (env.win.lanlan_config as Record<string, unknown>).model_type = 'pngtuber';
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      hostToken += 1;
      if (opts?.resultTarget) {
        opts.resultTarget.mounted = true;
        opts.resultTarget.stale = false;
        opts.resultTarget.hostToken = hostToken;
      }
      // Newer PNGTuber B marks active and writes newer config before A resumes
      hostToken += 1;
      (env.win.lanlan_config as Record<string, any>).pngtuber = { idle_image: '/newer-B.png' };
      return {};
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect((env.win.lanlan_config as Record<string, any>).pngtuber.idle_image).toBe('/newer-B.png');
    expect(toasts).toEqual([]);

    // (6) Greptile P1: Cross-type reload A (VRM -> PNGTuber) superseded by direct loadPNGTuberAvatar B
    // (advances hostToken without bumping _modelReloadGeneration) must NOT restore lanlan_config.model_type to 'vrm'.
    activeHostKind = 'vrm';
    latestRequestedHostKind = 'vrm';
    hasPngAdapter = true;
    (env.win.lanlan_config as Record<string, unknown>).model_type = 'live3d';
    (env.win.lanlan_config as Record<string, unknown>).live3d_sub_type = 'vrm';
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      // A mounts PNGTuber and records its hostToken
      hostToken += 1;
      activeHostKind = 'pngtuber';
      latestRequestedHostKind = 'pngtuber';
      if (opts?.resultTarget) {
        opts.resultTarget.mounted = true;
        opts.resultTarget.stale = false;
        opts.resultTarget.hostToken = hostToken;
      }
      // Direct loadPNGTuberAvatar call B finishes before A resumes (advances hostToken, no _modelReloadGeneration change)
      hostToken += 1;
      (env.win.lanlan_config as Record<string, any>).pngtuber = { idle_image: '/direct-B.png' };
      return {};
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect((env.win.lanlan_config as Record<string, any>).model_type).toBe('pngtuber');
    expect((env.win.lanlan_config as Record<string, any>).pngtuber.idle_image).toBe('/direct-B.png');

    // (6b) Cross-type reload A (VRM -> PNGTuber) returns stale:true without hostToken while direct call B mounted PNGTuber
    activeHostKind = 'vrm';
    latestRequestedHostKind = 'vrm';
    (env.win.lanlan_config as Record<string, unknown>).model_type = 'live3d';
    (env.win.lanlan_config as Record<string, unknown>).live3d_sub_type = 'vrm';
    env.win.loadPNGTuberAvatar = async (_cfg: unknown, opts?: Record<string, any>) => {
      hostToken += 1;
      activeHostKind = 'pngtuber';
      latestRequestedHostKind = 'pngtuber';
      if (opts?.resultTarget) {
        opts.resultTarget.stale = true;
      }
      return null;
    };
    await api.handleModelReload('Neko');
    expect(env.win._lastModelReloadResult).toBe(false);
    expect((env.win.lanlan_config as Record<string, any>).model_type).toBe('pngtuber');
  });
});
