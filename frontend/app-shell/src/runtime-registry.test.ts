import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import vm from 'node:vm';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { AppShellRegistry } from '@neko/shared-contracts';
import {
  APP_SHELL_REGISTRY_GLOBAL,
  createAppShellRegistry,
  ensureAppShellRegistry,
} from './runtime-registry';

// eslint-disable-next-line @typescript-eslint/consistent-type-imports
interface BuildModule {
  APP_SHELL_ENTRIES: ReadonlyArray<{
    id: string;
    entry: string;
    globalName: string;
    fileName: string;
  }>;
  buildAllEntries(options?: {
    watch?: boolean;
    outDir?: string;
    logLevel?: string;
  }): Promise<string[]>;
}

describe('runtime-registry contract', () => {
  it('registers and initializes domains idempotently', () => {
    const host: Record<string, unknown> = {};
    const registry = createAppShellRegistry(host);
    let calls = 0;

    registry.registerDomain('interpage', {
      init() {
        calls += 1;
      },
    });

    expect(registry.hasDomain('interpage')).toBe(true);
    expect(registry.isDomainInitialized('interpage')).toBe(false);
    expect(registry.listRegisteredDomains()).toEqual(['interpage']);
    expect(registry.listInitializedDomains()).toEqual([]);

    expect(registry.initDomain('interpage')).toBe(true);
    expect(calls).toBe(1);
    expect(registry.isDomainInitialized('interpage')).toBe(true);
    expect(registry.listInitializedDomains()).toEqual(['interpage']);

    // Repeated initDomain calls must be idempotent no-ops.
    expect(registry.initDomain('interpage')).toBe(false);
    expect(calls).toBe(1);
  });

  it('keeps first registration when the same domain is registered twice across bundles', () => {
    const host: Record<string, unknown> = {};
    const registry = createAppShellRegistry(host);
    const order: string[] = [];

    registry.registerDomain('cat-resource-registry', {
      init() {
        order.push('first');
      },
    });
    registry.registerDomain('cat-resource-registry', {
      init() {
        order.push('second');
      },
    });

    expect(registry.initDomain('cat-resource-registry')).toBe(true);
    expect(order).toEqual(['first']);
  });

  it('ensureAppShellRegistry reuses existing registry on host without wiping domains', () => {
    const host: Record<string, unknown> = {};
    const first = ensureAppShellRegistry(host);
    first.registerDomain('ui', { init() {} });

    const second = ensureAppShellRegistry(host);
    expect(second).toBe(first);
    expect(second.hasDomain('ui')).toBe(true);
    expect(host[APP_SHELL_REGISTRY_GLOBAL]).toBe(first);
  });

  it('rejects initDomain with explicit diagnostics when requiresGlobals are missing', () => {
    const host: Record<string, unknown> = {
      CrossWindowBus: {},
      nullGlobal: null,
    };
    const registry = createAppShellRegistry(host);
    let initCalled = false;

    registry.registerDomain('interpage', {
      requiresGlobals: ['CrossWindowBus', 'appState', 'YuiGuideCommon', 'nullGlobal'],
      init() {
        initCalled = true;
      },
    });

    expect(() => registry.initDomain('interpage')).toThrow(
      /Domain "interpage" missing required global\(s\): appState, YuiGuideCommon, nullGlobal/,
    );
    expect(initCalled).toBe(false);
    expect(registry.isDomainInitialized('interpage')).toBe(false);

    // Once upstream classic scripts populate the required globals, initDomain succeeds.
    host.appState = {};
    host.YuiGuideCommon = {};
    host.nullGlobal = false; // Defined falsy values are allowed.
    expect(registry.initDomain('interpage')).toBe(true);
    expect(initCalled).toBe(true);
    expect(registry.isDomainInitialized('interpage')).toBe(true);
  });

  it('throws clear errors on unregistered domains, bad inputs, failed init, and circular init', () => {
    const host: Record<string, unknown> = {};
    const registry = createAppShellRegistry(host);

    expect(() => registry.initDomain('missing-domain')).toThrow(
      /Domain "missing-domain" is not registered/,
    );

    expect(() => registry.registerDomain('', { init() {} })).toThrow(TypeError);
    expect(() => registry.registerDomain(' padded ', { init() {} })).toThrow(TypeError);
    expect(() =>
      registry.registerDomain('bad-init', {} as unknown as { init(): void }),
    ).toThrow(TypeError);
    expect(() =>
      registry.registerDomain('bad-reqs', {
        requiresGlobals: ['ok', ''] as string[],
        init() {},
      }),
    ).toThrow(TypeError);

    let attempt = 0;
    registry.registerDomain('flaky', {
      init() {
        attempt += 1;
        if (attempt === 1) {
          throw new Error('boom on first attempt');
        }
      },
    });
    expect(() => registry.initDomain('flaky')).toThrow('boom on first attempt');
    expect(registry.isDomainInitialized('flaky')).toBe(false);
    expect(registry.initDomain('flaky')).toBe(true);
    expect(registry.isDomainInitialized('flaky')).toBe(true);

    registry.registerDomain('self-loop', {
      init() {
        registry.initDomain('self-loop');
      },
    });
    expect(() => registry.initDomain('self-loop')).toThrow(/Circular initialization/);
    expect(registry.isDomainInitialized('self-loop')).toBe(false);
  });
});

describe('built IIFE bundles: strict zero-side-effect evaluation & zero-inline init.js', () => {
  let tempOutDir = '';
  let buildMod: BuildModule;

  beforeAll(async () => {
    const scriptDir = path.dirname(fileURLToPath(import.meta.url));
    const buildScriptUrl = pathToFileURL(path.resolve(scriptDir, '../scripts/build.mjs')).href;
    buildMod = (await import(buildScriptUrl)) as unknown as BuildModule;
    tempOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-app-shell-test-'));
    await buildMod.buildAllEntries({ outDir: tempOutDir, logLevel: 'silent' });
  }, 60_000);

  afterAll(() => {
    if (tempOutDir && fs.existsSync(tempOutDir)) {
      fs.rmSync(tempOutDir, { recursive: true, force: true });
    }
  });

  function createStrictBareWindowSandbox(options?: {
    document?: unknown;
    existingWindowProps?: Record<string, unknown>;
  }) {
    const windowReads: string[] = [];
    const windowWrites: string[] = [];
    const forbiddenHits: string[] = [];

    const backing: Record<string, unknown> = { ...(options?.existingWindowProps ?? {}) };
    const trackedWindow = new Proxy(backing, {
      get(target, prop, receiver) {
        if (typeof prop === 'string') {
          windowReads.push(prop);
        }
        return Reflect.get(target, prop, receiver);
      },
      set(target, prop, value) {
        if (typeof prop === 'string') {
          windowWrites.push(prop);
        }
        return Reflect.set(target, prop, value);
      },
      defineProperty(target, prop, descriptor) {
        if (typeof prop === 'string') {
          windowWrites.push(prop);
        }
        return Reflect.defineProperty(target, prop, descriptor);
      },
    });

    const trapFn = (name: string) => () => {
      forbiddenHits.push(`call:${name}`);
      throw new Error(`Forbidden side-effect call during bundle evaluation: ${name}`);
    };

    const trapObj = (name: string) =>
      new Proxy(
        {},
        {
          get(_target, prop) {
            forbiddenHits.push(`get:${name}.${String(prop)}`);
            throw new Error(
              `Forbidden side-effect access during bundle evaluation: ${name}.${String(prop)}`,
            );
          },
        },
      );

    const sandbox: Record<string, unknown> = {
      window: trackedWindow,
      document: options && 'document' in options ? options.document : trapObj('document'),
      fetch: trapFn('fetch'),
      XMLHttpRequest: trapFn('XMLHttpRequest'),
      WebSocket: trapFn('WebSocket'),
      localStorage: trapObj('localStorage'),
      sessionStorage: trapObj('sessionStorage'),
      setTimeout: trapFn('setTimeout'),
      setInterval: trapFn('setInterval'),
      requestAnimationFrame: trapFn('requestAnimationFrame'),
      addEventListener: trapFn('addEventListener'),
    };
    const initialContextKeys = new Set(Object.keys(sandbox));
    const context = vm.createContext(sandbox);
    return {
      backing,
      context,
      windowReads,
      windowWrites,
      forbiddenHits,
      addedContextKeys: () =>
        Object.keys(sandbox).filter((key) => !initialContextKeys.has(key)),
    };
  }

  it('emits all expected IIFE bundles', () => {
    const fileNames = buildMod.APP_SHELL_ENTRIES.map((spec) => spec.fileName);
    expect(fileNames).toEqual([
      'neko-pet-shell.iife.js',
      'neko-chat-shell.iife.js',
      'neko-avatar-buttons-base.iife.js',
      'neko-minimized-preview.iife.js',
      'neko-settings-window.iife.js',
      'neko-character-profile-sync.iife.js',
      'neko-storage-location.iife.js',
      'init.js',
    ]);
    for (const fileName of fileNames) {
      const fullPath = path.join(tempOutDir, fileName);
      expect(fs.existsSync(fullPath)).toBe(true);
      expect(fs.statSync(fullPath).size).toBeGreaterThan(0);
    }
  });

  it.each([
    'neko-pet-shell.iife.js',
    'neko-chat-shell.iife.js',
    'neko-avatar-buttons-base.iife.js',
    'neko-minimized-preview.iife.js',
    'neko-settings-window.iife.js',
    'neko-character-profile-sync.iife.js',
    'neko-storage-location.iife.js',
  ])(
    '%s evaluates in a bare window={} with 0 DOM/network/timer/global side effects',
    (fileName) => {
      const bundlePath = path.join(tempOutDir, fileName);
      const code = fs.readFileSync(bundlePath, 'utf8');

      // Strict CSP check: emitted bundle must never use eval() or Function constructor.
      expect(code).not.toMatch(/\beval\s*\(/);
      expect(code).not.toMatch(/\bnew\s+Function\s*\(/);

      const env = createStrictBareWindowSandbox();
      vm.runInContext(code, env.context, { filename: bundlePath });

      expect(env.forbiddenHits).toEqual([]);
      expect(env.addedContextKeys()).toEqual([]);
      expect(env.windowReads).toEqual([APP_SHELL_REGISTRY_GLOBAL]);
      expect(env.windowWrites).toEqual([APP_SHELL_REGISTRY_GLOBAL]);

      const registry = env.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(registry).toBeDefined();
      expect(typeof registry.registerDomain).toBe('function');
      expect(typeof registry.initDomain).toBe('function');
    },
  );

  it.each([0, 1, 2])(
    'loads storage once in the memory browser, retrying failed request %i without auto-start',
    async (failAt) => {
      const memoryBrowser = fs.readFileSync(
        fileURLToPath(new URL('../../../static/js/memory_browser.js', import.meta.url)),
        'utf8',
      );
      const start = memoryBrowser.indexOf('let standaloneStorageLoad = null;');
      const end = memoryBrowser.indexOf('async function showStandaloneStorageMaintenanceOverlay(', start);
      expect(start).toBeGreaterThanOrEqual(0);
      expect(end).toBeGreaterThan(start);

      const bundle = '/static/dist/app-shell/neko-storage-location.iife.js';
      const init = '/static/dist/app-shell/init.js';
      const loaded: string[] = [];
      function createScript() {
        const attrs = new Map<string, string>();
        return {
          src: '',
          setAttribute(name: string, value: string) { attrs.set(name, value); },
          getAttribute(name: string) { return attrs.get(name) ?? null; },
          remove() {},
          onload() {},
          onerror() {},
        };
      }
      type Script = ReturnType<typeof createScript>;
      const window: Record<string, unknown> = { addEventListener() {} };
      const document = {
        currentScript: null as Script | null,
        createElement: createScript,
        body: {
          appendChild(script: Script) {
            loaded.push(script.src);
            queueMicrotask(() => {
              if (loaded.length === failAt) return script.onerror();
              document.currentScript = script;
              try {
                const fileName = path.basename(script.src);
                vm.runInContext(fs.readFileSync(path.join(tempOutDir, fileName), 'utf8'), context);
                script.onload();
              } finally {
                document.currentScript = null;
              }
            });
          },
        },
      };
      const context = vm.createContext({ window, document });
      const load: () => Promise<void> = vm.runInContext(
        memoryBrowser.slice(start, end) + '\nensureStandaloneStorage;',
        context,
      );
      const results = await Promise.allSettled([load(), load()]);
      expect(results.map((result) => result.status)).toEqual(
        failAt ? ['rejected', 'rejected'] : ['fulfilled', 'fulfilled'],
      );
      if (failAt) await load();
      expect(window.appStorageLocation).toMatchObject({ enterExternalMaintenanceMode: expect.any(Function) });
      expect(window).not.toHaveProperty('__nekoStorageLocationStartupBarrier');
      expect(window).not.toHaveProperty('waitForStorageLocationStartupBarrier');
      await load();
      const expected = [bundle, init];
      if (failAt) expected.splice(failAt, 0, expected[failAt - 1]);
      expect(loaded).toEqual(expected);
    },
  );

  it('init.js is a safe no-op without document or currentScript and activates data-init-domain synchronously', () => {
    const petBundlePath = path.join(tempOutDir, 'neko-pet-shell.iife.js');
    const initBundlePath = path.join(tempOutDir, 'init.js');
    const petCode = fs.readFileSync(petBundlePath, 'utf8');
    const initCode = fs.readFileSync(initBundlePath, 'utf8');

    expect(initCode).not.toMatch(/\beval\s*\(/);
    expect(initCode).not.toMatch(/\bnew\s+Function\s*\(/);

    // 1. Bare window without document -> safe no-op, 0 writes.
    const noDocEnv = createStrictBareWindowSandbox({ document: undefined });
    vm.runInContext(initCode, noDocEnv.context, { filename: initBundlePath });
    expect(noDocEnv.forbiddenHits).toEqual([]);
    expect(noDocEnv.windowWrites).toEqual([]);
    expect(noDocEnv.addedContextKeys()).toEqual([]);

    // 2. document.currentScript === null -> safe no-op, 0 writes.
    const nullScriptEnv = createStrictBareWindowSandbox({
      document: { currentScript: null },
    });
    vm.runInContext(initCode, nullScriptEnv.context, { filename: initBundlePath });
    expect(nullScriptEnv.forbiddenHits).toEqual([]);
    expect(nullScriptEnv.windowWrites).toEqual([]);

    // 3. Activate comma-separated domains via dataset.initDomain after bundle registration.
    const docState: { currentScript: unknown } = { currentScript: null };
    const activeEnv = createStrictBareWindowSandbox({
      document: docState,
      existingWindowProps: { appState: { ready: true } },
    });
    vm.runInContext(petCode, activeEnv.context, { filename: petBundlePath });
    const registry = activeEnv.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;

    const initializedOrder: string[] = [];
    registry.registerDomain('alpha', {
      requiresGlobals: ['appState'],
      init() {
        initializedOrder.push('alpha');
      },
    });
    registry.registerDomain('beta', {
      init() {
        initializedOrder.push('beta');
      },
    });

    docState.currentScript = { dataset: { initDomain: 'alpha, beta' } };
    vm.runInContext(initCode, activeEnv.context, { filename: initBundlePath });
    expect(initializedOrder).toEqual(['alpha', 'beta']);

    // 4. Fallback to getAttribute('data-init-domain') when dataset is unavailable.
    registry.registerDomain('gamma', {
      init() {
        initializedOrder.push('gamma');
      },
    });
    docState.currentScript = {
      getAttribute(attr: string) {
        return attr === 'data-init-domain' ? 'gamma' : null;
      },
    };
    vm.runInContext(initCode, activeEnv.context, { filename: initBundlePath });
    expect(initializedOrder).toEqual(['alpha', 'beta', 'gamma']);

    // 5. Explicit error if init.js activates a domain before any bundle created __NEKO_APP_SHELL__.
    const missingRegistryEnv = createStrictBareWindowSandbox({
      document: { currentScript: { dataset: { initDomain: 'interpage' } } },
    });
    expect(() =>
      vm.runInContext(initCode, missingRegistryEnv.context, { filename: initBundlePath }),
    ).toThrow(/window\.__NEKO_APP_SHELL__ is not defined/);
  });

  it('loading two built bundles into the same window preserves existing registered domains with 0 extra writes', () => {
    const petPath = path.join(tempOutDir, 'neko-pet-shell.iife.js');
    const avatarPath = path.join(tempOutDir, 'neko-avatar-buttons-base.iife.js');
    const petCode = fs.readFileSync(petPath, 'utf8');
    const avatarCode = fs.readFileSync(avatarPath, 'utf8');

    const env = createStrictBareWindowSandbox();
    vm.runInContext(petCode, env.context, { filename: petPath });
    const registry = env.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    registry.registerDomain('pre-registered', { init() {} });

    env.windowWrites.length = 0;
    vm.runInContext(avatarCode, env.context, { filename: avatarPath });

    expect(env.forbiddenHits).toEqual([]);
    expect(env.windowWrites).toEqual([]);
    expect(env.backing[APP_SHELL_REGISTRY_GLOBAL]).toBe(registry);
    expect(registry.hasDomain('pre-registered')).toBe(true);
  });
});
