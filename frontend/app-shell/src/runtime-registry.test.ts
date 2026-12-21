import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { appShellTestBuild, hostDocument, prepareHostInit, readExpandedTemplate, repoPath, templateScriptSlots } from '../test/built-shell';
import {
  APP_SHELL_REGISTRY_GLOBAL,
  createAppShellRegistry,
  ensureAppShellRegistry,
} from './runtime-registry';

const terminalDomains = ['app-readonly-lock', 'app-terminal-control', 'session-control-store'];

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
  beforeAll(() => {
    tempOutDir = appShellTestBuild().outDir;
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

  it('emits every expected app-shell entry', () => {
    const fileNames = appShellTestBuild().entries;
    expect(fileNames).toEqual([
      'neko-pet-shell.iife.js',
      'neko-chat-shell.iife.js',
      'neko-avatar-buttons-base.iife.js',
      'neko-minimized-preview.iife.js',
      'neko-guide-core.iife.js',
      'neko-chat-sync.iife.js',
      'neko-drawing-guess.iife.js',
      'neko-visit-persona.iife.js',
      'neko-terminal-boot.iife.js',
      'neko-prompt-shared.iife.js',
      'neko-agent-hud.iife.js',
      'neko-crop-overlay.iife.js',
      'neko-screen-inspection.js',
      'neko-settings-window.iife.js',
      'neko-storage-location.iife.js',
      'init.js',
    ]);
    expect(fs.readdirSync(tempOutDir).sort()).toEqual([...fileNames].sort());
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
    'neko-chat-sync.iife.js',
    'neko-drawing-guess.iife.js',
    'neko-visit-persona.iife.js',
    'neko-terminal-boot.iife.js',
    'neko-prompt-shared.iife.js',
    'neko-agent-hud.iife.js',
    'neko-settings-window.iife.js',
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
      for (const name of terminalDomains) {
        expect(registry.hasDomain(name)).toBe(fileName === 'neko-terminal-boot.iife.js');
      }
    },
  );

  it('exposes only the guide helpers to classic tutorial pages without booting a shell', () => {
    const code = fs.readFileSync(path.join(tempOutDir, 'neko-guide-core.iife.js'), 'utf8');
    const env = createStrictBareWindowSandbox();
    vm.runInContext(code, env.context);

    expect(code).not.toMatch(/\beval\s*\(|\bnew\s+Function\s*\(/);
    expect(env.forbiddenHits).toEqual([]);
    expect(env.addedContextKeys()).toEqual(['NekoGuideCore']);
    expect(env.windowReads).toEqual([]);
    expect(env.windowWrites).toEqual([]);
    const guide = env.context.NekoGuideCore as typeof import('./entries/guide-core');
    expect(guide.GUIDE_EVENTS.PLUGIN_DASHBOARD_HANDOFF_EVENT).toBe('neko:yui-guide:plugin-dashboard:start');
    expect(guide.narrationResumeOffsetMs(6000, 7000)).toBe(5600);
    expect(guide.trackInterruptShakeMotion(guide.createInterruptShakeMotion(), { x: 0, y: 0, at: 1 })).toBeNull();
  });

  it.each([
    ['neko-pet-shell.iife.js', 'index.html'],
    ['neko-chat-shell.iife.js', 'chat.html'],
    ['neko-chat-sync.iife.js', 'character_card_manager.html'],
  ])('%s installs the chat domains at the synchronous slots in %s', (fileName, template) => {
    const globalByDomain = {
      'app-chat-text-utils': 'appChatTextUtils',
      'app-chat-avatar-image': 'appChatAvatarImage',
      'app-chat-avatar-state': 'appChatAvatarState',
      'app-chat-avatar-editor': 'appChatAvatarEditor',
      'app-chat-avatar': 'appChatAvatar',
      'app-chat-adapter': 'AssistantTurnPipeline',
      'app-reply-tail': 'nekoReplyTail',
      'app-chat-export': 'appChatExport',
      'app-chat-sync': 'nekoChatSync',
    };
    type Domain = keyof typeof globalByDomain;
    const isChatDomain = (name: string): name is Domain => Object.prototype.hasOwnProperty.call(globalByDomain, name);
    const expected = template === 'character_card_manager.html'
      ? ['app-chat-sync'] : Object.keys(globalByDomain);
    const slots = templateScriptSlots(template).filter(isChatDomain);
    expect(slots).toEqual(expected);
    const listeners: string[] = [];
    const subscribe = (name: string) => { listeners.push(name); };
    const currentScript = { dataset: { initDomain: '' }, src: '/static/dist/app-shell/init.js?v=slot' };
    const host: Record<string, unknown> = {
      appState: {},
      location: { href: 'http://localhost/', pathname: '/' },
      addEventListener: subscribe,
    };
    const context = vm.createContext({
      window: host,
      document: { currentScript, readyState: 'loading', addEventListener: subscribe },
      URL, setTimeout: () => 0,
    });
    vm.runInContext(fs.readFileSync(path.join(tempOutDir, fileName), 'utf8'), context);
    const registry = host[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(registry.listRegisteredDomains().filter(isChatDomain).sort()).toEqual([...expected].sort());
    const activate = fs.readFileSync(path.join(tempOutDir, 'init.js'), 'utf8');
    for (const name of slots) {
      expect(host[globalByDomain[name]]).toBeUndefined();
      currentScript.dataset.initDomain = name;
      vm.runInContext(activate, context);
      const installed = host[globalByDomain[name]];
      expect(installed).toBeDefined();
      const count = listeners.length;
      vm.runInContext(activate, context);
      expect(host[globalByDomain[name]]).toBe(installed);
      expect(listeners).toHaveLength(count);
    }
    expect(registry.listInitializedDomains()).toEqual(expected);
    if (template === 'character_card_manager.html') {
      expect(host.AssistantTurnPipeline).toBeUndefined();
      expect(host.appChatExport).toBeUndefined();
    }
  });

  const hosts = [
    { template: 'index.html', pathname: '/', plan: 'pet-all', first: '/static/libs/APlayer.min.js' },
    { template: 'chat.html', pathname: '/chat', plan: 'chat-all', first: '/static/libs/ogg-opus-decoder.min.js' },
  ] as const;

  it.each(hosts)('$plan runs once in the head and advances at each real classic-script boundary', ({
    template, pathname, plan, first,
  }) => {
    const doc = hostDocument(template, pathname);
    const browser = doc.defaultView!;
    try {
      const scripts = [...doc.querySelectorAll<HTMLScriptElement>('script[src]')];
      const entries = scripts.filter(script => new URL(script.src).pathname === '/static/dist/app-shell/init.js');
      expect(entries).toHaveLength(1);
      expect(doc.querySelectorAll('script[data-init-domain]')).toHaveLength(1);
      expect(entries[0].parentElement).toBe(doc.head);
      expect(entries[0].dataset.initDomain).toBe(plan);
      expect(entries[0].matches('[async],[defer],[nomodule],[type="module"]')).toBe(false);
      const dependencies = scripts.filter(script => script.hasAttribute('data-shell-dependency'));
      expect(new URL(dependencies[0].src).pathname).toBe(first);

      const actual: string[] = [];
      const errors: string[] = [];
      const unregistered: string[] = [];
      const env = createStrictBareWindowSandbox();
      const hostBundle = plan === 'pet-all' ? 'neko-pet-shell.iife.js' : 'neko-chat-shell.iife.js';
      browser.addEventListener('error', event => { event.preventDefault(); errors.push(event.message); });
      const detach = vi.spyOn(doc, 'removeEventListener');
      const init = prepareHostInit(doc, name => {
        const registry = env.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
        if (!registry.hasDomain(name)) unregistered.push(name);
        actual.push(name);
        return true;
      });
      for (const script of scripts) {
        if (script === entries[0]) {
          const registry = env.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
          expect(registry.listRegisteredDomains()).toEqual(terminalDomains);
          init.run();
          expect(actual.slice(-3)).toEqual(terminalDomains);
          expect(doc.currentScript).toBeNull();
          // Same path and query do not authorize an unmarked dynamic copy,
          // a cross-origin script, a non-classic script or an early successor.
          for (const change of [
            (copy: HTMLScriptElement) => copy.removeAttribute('data-shell-dependency'),
            (copy: HTMLScriptElement) => { copy.src = 'https://other.test' + first + '?v=a%2Bb%26c'; },
            (copy: HTMLScriptElement) => { copy.src = first + '?v=different'; },
            (copy: HTMLScriptElement) => { copy.src += '&copy=1'; },
            (copy: HTMLScriptElement) => { copy.type = 'module'; },
            (copy: HTMLScriptElement) => { copy.defer = true; },
            (copy: HTMLScriptElement) => { copy.async = true; },
            (copy: HTMLScriptElement) => { copy.noModule = true; },
          ]) {
            const copy = dependencies[0].cloneNode(true) as HTMLScriptElement;
            change(copy);
            doc.head.append(copy);
            init.complete(copy);
            copy.remove();
          }
          init.complete(dependencies[1], 'error');
          expect(actual.slice(-3)).toEqual(terminalDomains);
          continue;
        }
        const src = script.getAttribute('src')!.split(/[?#]/, 1)[0];
        actual.push(src);
        if (src === '/static/dist/app-shell/neko-terminal-boot.iife.js' || src === '/static/dist/app-shell/' + hostBundle) {
          const file = path.join(tempOutDir, path.basename(src));
          vm.runInContext(fs.readFileSync(file, 'utf8'), env.context, { filename: file });
        }
        // A failed classic script must release its slot just like a successful
        // one. Dispatch a second signal to catch duplicate activation.
        if (script.hasAttribute('data-shell-dependency')) {
          const before = actual.length;
          script.dispatchEvent(new browser.Event('load'));
          script.dispatchEvent(new browser.Event('error'));
          const wrongVersion = script.cloneNode() as HTMLScriptElement;
          wrongVersion.src = src + '?v=wrong';
          script.after(wrongVersion);
          init.complete(wrongVersion);
          wrongVersion.remove();
          expect(actual.length, src).toBe(before);
        }
        init.complete(script, script === dependencies[0] ? 'error' : 'load');
        init.complete(script);
      }
      expect(actual).toEqual(templateScriptSlots(template));
      expect(unregistered).toEqual([]);
      expect(env.forbiddenHits).toEqual([]);
      expect(errors).toEqual([]);
      expect(detach).toHaveBeenCalledWith('load', expect.any(Function), true);
      expect(detach).toHaveBeenCalledWith('error', expect.any(Function), true);
      expect(detach).toHaveBeenCalledWith('DOMContentLoaded', expect.any(Function));
    } finally {
      browser.close();
    }
  });

  it.each(hosts)('$plan keeps later slots live after early and deferred initializer failures', ({
    template, pathname,
  }) => {
    const doc = hostDocument(template, pathname);
    const browser = doc.defaultView!;
    try {
      const calls: string[] = [];
      const errors: string[] = [];
      browser.addEventListener('error', event => { event.preventDefault(); errors.push(event.message); });
      const init = prepareHostInit(doc, name => {
        calls.push(name);
        if (name === 'app-readonly-lock' || name === 'app-state') throw new Error('failed ' + name);
        return true;
      });
      expect(init.run).toThrow('failed app-readonly-lock');
      expect(calls).toEqual(terminalDomains);
      for (const script of doc.querySelectorAll('script[data-shell-dependency]')) {
        init.complete(script);
      }
      doc.dispatchEvent(new browser.Event('DOMContentLoaded'));
      expect(errors).toEqual(['failed app-state']);
      expect(calls).toEqual(templateScriptSlots(template).filter(slot => !slot.startsWith('/')));
    } finally {
      browser.close();
    }
  });

  it.each(hosts)('$plan reports its first missing dependency and ignores late loads after parsing', ({
    template, pathname, plan, first,
  }) => {
    const doc = hostDocument(template, pathname);
    const browser = doc.defaultView!;
    try {
      const calls: string[] = [];
      const errors: string[] = [];
      browser.addEventListener('error', event => { event.preventDefault(); errors.push(event.message); });
      const init = prepareHostInit(doc, name => { calls.push(name); return true; });
      init.run();
      doc.dispatchEvent(new browser.Event('DOMContentLoaded'));
      expect(errors).toHaveLength(1);
      expect(errors[0]).toContain(plan);
      expect(errors[0]).toContain(first);
      for (const script of doc.querySelectorAll('script[data-shell-dependency]')) {
        init.complete(script);
      }
      doc.dispatchEvent(new browser.Event('DOMContentLoaded'));
      expect(calls).toEqual(terminalDomains);
      expect(errors).toHaveLength(1);
    } finally {
      browser.close();
    }
  });

  it.each(['pet', 'chat'])('%s activates the terminal lock before any page hooks', (shell) => {
    const listeners: string[] = [];
    const doc = {
      readyState: 'loading',
      currentScript: { dataset: { initDomain: '' } },
      addEventListener: (name: string) => listeners.push('document:' + name),
      getElementById: () => null,
    };
    const env = createStrictBareWindowSandbox({
      document: doc,
      existingWindowProps: {
        document: doc,
        addEventListener: (name: string) => listeners.push('window:' + name),
      },
    });
    const boot = fs.readFileSync(path.join(tempOutDir, 'neko-terminal-boot.iife.js'), 'utf8');
    const bundle = fs.readFileSync(path.join(tempOutDir, 'neko-' + shell + '-shell.iife.js'), 'utf8');
    const init = fs.readFileSync(path.join(tempOutDir, 'init.js'), 'utf8');
    vm.runInContext(boot, env.context);
    const registry = env.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(listeners).toEqual([]);
    expect(registry.listInitializedDomains()).toEqual([]);
    expect(registry.listRegisteredDomains()).toEqual(terminalDomains);
    for (const name of terminalDomains) {
      doc.currentScript.dataset.initDomain = name;
      vm.runInContext(init, env.context);
    }
    expect(registry.listInitializedDomains()).toEqual(terminalDomains);
    expect(listeners[0]).toBe('window:pointerdown');
    expect(listeners.indexOf('window:voice-input-socket-open')).toBeGreaterThan(listeners.indexOf('window:click'));
    expect(env.backing.nekoReadonlyLock).toBeDefined();
    expect(env.backing.nekoTerminalControl).toBeDefined();
    expect(env.backing.nekoSessionControl).toBeDefined();
    const terminalListeners = [...listeners];
    const session = env.backing.nekoSessionControl;
    vm.runInContext(bundle, env.context);
    expect(env.backing[APP_SHELL_REGISTRY_GLOBAL]).toBe(registry);
    expect(registry.hasDomain('app-widget-mode')).toBe(shell === 'pet');
    expect(registry.listInitializedDomains()).toEqual(terminalDomains);
    doc.currentScript.dataset.initDomain = terminalDomains.join(',');
    vm.runInContext(init, env.context);
    expect(listeners).toEqual(terminalListeners);
    expect(env.backing.nekoSessionControl).toBe(session);
    expect(env.backing.appState).toBeUndefined();
    expect(env.backing.init_app).toBeUndefined();

    doc.currentScript.dataset.initDomain = 'app-state,app';
    vm.runInContext(init, env.context);
    const state = env.backing.appState;
    expect(state).toBeDefined();
    expect(typeof env.backing.init_app).toBe('function');
    expect(typeof env.backing.initUniversalTutorialManagerAfterStorageBarrier).toBe('function');
    expect(listeners).toContain('document:DOMContentLoaded');
    const installed = [...listeners];
    vm.runInContext(init, env.context);
    expect(listeners).toEqual(installed);
    expect(env.backing.appState).toBe(state);
    expect(env.forbiddenHits).toEqual([]);
  });

  it.each([
    ['drawing-guess', 'app-state', 'appState'],
    ['visit-persona', 'visit-persona-panel', 'openVisitPersonaPreview'],
  ])('%s initializes the requested subpage domain without the main windows', (page, domain, exposed) => {
    const doc = { readyState: 'loading', addEventListener() {}, currentScript: { dataset: { initDomain: domain } } };
    const env = createStrictBareWindowSandbox({ document: doc });
    vm.runInContext(fs.readFileSync(path.join(tempOutDir, 'neko-' + page + '.iife.js'), 'utf8'), env.context);
    const registry = env.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    expect(registry.hasDomain('app')).toBe(false);
    expect(registry.hasDomain('app-terminal-control')).toBe(false);
    expect(registry.hasDomain('app-state')).toBe(page === 'drawing-guess');
    expect(registry.hasDomain('visit-persona-panel')).toBe(page === 'visit-persona');
    expect(env.backing[exposed]).toBeUndefined();
    vm.runInContext(fs.readFileSync(path.join(tempOutDir, 'init.js'), 'utf8'), env.context);
    expect(env.backing[exposed]).toBeDefined();
    expect(registry.listInitializedDomains()).toEqual([domain]);
    expect(env.forbiddenHits).toEqual([]);
  });

  const promptSlots = ['app-prompt-shared'];
  const hudSlots = ['app-nekopower-ask', ...promptSlots, 'app-plugin-views'];
  const chatSlots = [
    'app-recommendations', ...promptSlots, 'app-cat-mind', 'app-cat-mind-debug',
    'app-music-dispatch', 'app-proactive', 'app-nekopower-ask', 'app-plugin-views',
    'app-agent', 'app-theater-runtime',
  ];
  const petSlots = [
    'app-nekopower-ask', 'app-recommendations', 'app-cat-mind', 'app-cat-mind-debug',
    'app-music-dispatch', 'app-proactive', 'app-plugin-views', 'app-agent', ...promptSlots,
    'app-autostart-provider', 'app-context-prompt', 'app-autostart-prompt',
    'app-theater-runtime', 'app-auto-goodbye',
  ];
  it.each([
    { page: 'index', entry: 'pet-shell', slots: petSlots },
    { page: 'chat', entry: 'chat-shell', slots: chatSlots },
    { page: 'agenthud', entry: 'agent-hud', slots: hudSlots },
    ...['avatar_tool_editor', 'memory_browser', 'theater', 'visit_persona'].map(
      page => ({ page, entry: 'prompt-shared', slots: promptSlots }),
    ),
  ])('$page registers its feature domains before their original script slots', ({ page, entry, slots }) => {
    const fileName = `neko-${entry}.iife.js`;
    const env = createStrictBareWindowSandbox();
    vm.runInContext(fs.readFileSync(path.join(tempOutDir, fileName), 'utf8'), env.context);
    const registry = env.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
    const isFeature = (name: string) => petSlots.includes(name);
    expect(registry.listInitializedDomains()).toEqual([]);
    expect(registry.listRegisteredDomains().filter(isFeature).sort()).toEqual([...slots].sort());

    const html = readExpandedTemplate(`${page}.html`);
    const activated: string[] = [];
    for (const script of html.matchAll(/<script\b[^>]*\bdata-init-domain="([^"]+)"[^>]*>/g)) {
      const features = script[1].split(',').map(name => name.trim()).filter(isFeature);
      if (!features.length) continue;
      expect(script[0]).toContain('/static/dist/app-shell/init.js');
      expect(html.slice(0, script.index)).toContain('/static/dist/app-shell/' + fileName);
      activated.push(...features);
    }
    expect(activated).toEqual(slots);
  });

  it('keeps media activation local to each host and out of other bundles', () => {
    const shared = [
      'desktop-capture-provider',
      'app-audio-playback',
      'app-spatial-audio',
      'app-voice-readiness',
      'app-audio-capture',
      'app-capture-mask',
      'app-screen',
      'app-crop',
      'app-buttons',
    ];
    const petOnly = [
      'app-muted-lipsync',
      'app-desktop-window-sensing',
      'app-activity-signal',
      'app-game-voice-control',
    ];
    const media = [...shared, ...petOnly];
    for (const [entry, domains] of [
      ['pet-shell', media],
      ['chat-shell', shared],
      ['drawing-guess', ['app-audio-playback']],
      ['avatar-buttons-base', []],
      ['minimized-preview', []],
    ] as const) {
      const bundlePath = path.join(tempOutDir, `neko-${entry}.iife.js`);
      const code = fs.readFileSync(bundlePath, 'utf8');
      const env = createStrictBareWindowSandbox();
      vm.runInContext(code, env.context, { filename: bundlePath });
      const registry = env.backing[APP_SHELL_REGISTRY_GLOBAL] as AppShellRegistry;
      expect(media.filter(name => registry.hasDomain(name))).toEqual(domains);
      expect(registry.listInitializedDomains()).toEqual([]);
      expect(code).not.toContain('capturehandlechange');
      if (entry === 'pet-shell' || entry === 'chat-shell') {
        expect(registry.initDomain('desktop-capture-provider')).toBe(true);
        expect(registry.initDomain('desktop-capture-provider')).toBe(false);
        expect(env.backing.getDesktopCaptureProvider).toBeTypeOf('function');
        expect(registry.initDomain('app-voice-readiness')).toBe(true);
        expect(env.backing.createVoiceCaptureReadiness).toBeTypeOf('function');
        expect(() => registry.initDomain('app-audio-capture')).toThrow(/appState/);
      }
      expect(env.forbiddenHits).toEqual([]);
    }
  });

  it('exposes the standalone desktop crop API synchronously without loading a host', () => {
    const bundlePath = path.join(tempOutDir, 'neko-crop-overlay.iife.js');
    const source = fs.readFileSync(bundlePath, 'utf8');
    expect(source).not.toMatch(/\beval\s*\(|\bnew\s+Function\s*\(/);
    const env = createStrictBareWindowSandbox();
    vm.runInContext(source, env.context, { filename: bundlePath });
    expect(env.forbiddenHits).toEqual([]);
    expect(env.windowWrites).toEqual(['appCrop']);
    expect(env.backing.appCrop).toMatchObject({
      cropImage: expect.any(Function),
      cancel: expect.any(Function),
    });
  });

  it('delivers screen inspection as a lazy standalone ES module', async () => {
    const modulePath = path.join(tempOutDir, 'neko-screen-inspection.js');
    const source = fs.readFileSync(modulePath, 'utf8');
    expect(source).not.toMatch(/\beval\s*\(|\bnew\s+Function\s*\(/);
    const moduleUrl = 'data:text/javascript;base64,' + Buffer.from(source).toString('base64');
    const inspection = await import(/* @vite-ignore */ moduleUrl);
    expect(inspection.handleScreenInspection).toBeTypeOf('function');
    const sent: string[] = [];
    const socket = { readyState: 1, send: (message: string) => sent.push(message) };
    await inspection.handleScreenInspection({ operation: 'overview' }, { socket: null }, socket);
    expect(sent).toEqual([]);
  });
  it.each([
    { failAt: 0, src: '', query: '' },
    { failAt: 0, src: '/static/js/memory_browser.js?lang=ja', query: '' },
    { failAt: 1, src: '/static/js/memory_browser.js?lang=ja&v=build-1#ignored', query: '?v=build-1' },
    { failAt: 2, src: '/static/js/memory_browser.js?v=build%262&lang=en', query: '?v=build%262' },
  ])(
    'loads storage once in the memory browser for $src, retrying failed request $failAt without auto-start',
    async ({ failAt, src, query }) => {
      const memoryBrowser = fs.readFileSync(
        repoPath('static/js/memory_browser.js'),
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
        baseURI: 'https://neko.test/memory_browser',
        currentScript: (src ? { ...createScript(), src } : null) as Script | null,
        createElement: createScript,
        body: {
          appendChild(script: Script) {
            loaded.push(script.src);
            queueMicrotask(() => {
              if (loaded.length === failAt) return script.onerror();
              document.currentScript = script;
              try {
                const fileName = path.basename(new URL(script.src, document.baseURI).pathname);
                vm.runInContext(fs.readFileSync(path.join(tempOutDir, fileName), 'utf8'), context);
                script.onload();
              } finally {
                document.currentScript = null;
              }
            });
          },
        },
      };
      const context = vm.createContext({ window, document, URL });
      const load: () => Promise<void> = vm.runInContext(
        memoryBrowser.slice(start, end) + '\nensureStandaloneStorage;',
        context,
      );
      // Maintenance runs after the page script has finished evaluating.
      document.currentScript = null;
      const results = await Promise.allSettled([load(), load()]);
      expect(results.map((result) => result.status)).toEqual(
        failAt ? ['rejected', 'rejected'] : ['fulfilled', 'fulfilled'],
      );
      if (failAt) await load();
      expect(window.appStorageLocation).toMatchObject({ enterExternalMaintenanceMode: expect.any(Function) });
      expect(window).not.toHaveProperty('__nekoStorageLocationStartupBarrier');
      expect(window).not.toHaveProperty('waitForStorageLocationStartupBarrier');
      await load();
      const expected = [bundle + query, init + query];
      if (failAt) expected.splice(failAt, 0, expected[failAt - 1]);
      expect(loaded).toEqual(expected);
    },
  );

  it('keeps later initializers synchronous after failure and exposes every error', () => {
    const code = fs.readFileSync(path.join(tempOutDir, 'init.js'), 'utf8');
    const calls: string[] = [];
    const errors: unknown[] = [];
    const first = new Error('early initializer failed');
    const second = new Error('later initializer failed');
    const context = {
      window: { __NEKO_APP_SHELL__: {
        initDomain(name: string) {
          calls.push(name);
          if (name === 'early') throw first;
          if (name === 'middle') throw second;
          return true;
        },
      } },
      document: { currentScript: { dataset: { initDomain: 'early, middle, final' } } },
      reportError: (error: unknown) => errors.push(error),
    };
    expect(() => vm.runInNewContext(code, context)).toThrow(first);
    expect(calls).toEqual(['early', 'middle', 'final']);
    expect(errors).toEqual([second]);
  });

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
