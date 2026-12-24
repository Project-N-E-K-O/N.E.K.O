import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetCachedToolbarCsrfTokenForTest } from './compactToolbarMutation';
import {
  COMPACT_TOOLBAR_PLUGIN_MODES_STORAGE_KEY,
  enableNekoPowerMaster,
  fetchToolbarPlugins,
  persistToolbarPluginOverrides,
  readStoredToolbarPluginOverrides,
  resolveToolbarPluginAction,
  runToolbarPluginQuickAction,
  toggleToolbarPlugin,
  type ToolbarPluginSummary,
} from './compactToolbarPlugins';

const LIFEKIT: ToolbarPluginSummary = {
  id: 'lifekit',
  name: 'LifeKit',
  description: 'Daily utilities',
  short_description: 'Utilities',
  status: 'running',
  has_panel: true,
  in_development: false,
  toolbar: null,
  quick_actions: [
    { id: 'weather', name: 'Weather', description: 'Check weather', priority: 10 },
    { id: 'pomodoro', name: 'Pomodoro', description: 'Focus timer', priority: 5 },
  ],
};

const MCP_ADAPTER: ToolbarPluginSummary = {
  id: 'mcp_adapter',
  name: 'MCP Adapter',
  description: 'External MCP tools',
  short_description: 'MCP',
  status: 'running',
  has_panel: true,
  in_development: false,
  toolbar: null,
  quick_actions: [],
};

const WEB_SEARCH: ToolbarPluginSummary = {
  id: 'web_search',
  name: 'Web Search',
  description: 'Search the web',
  short_description: 'Search',
  status: 'stopped',
  has_panel: false,
  in_development: false,
  toolbar: null,
  quick_actions: [],
};

beforeEach(() => {
  window.localStorage.removeItem(COMPACT_TOOLBAR_PLUGIN_MODES_STORAGE_KEY);
  resetCachedToolbarCsrfTokenForTest();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity;
});

describe('resolveToolbarPluginAction (3-tier precedence)', () => {
  it('auto-detects by capability: quick_actions > has_panel > toggle', () => {
    expect(resolveToolbarPluginAction(LIFEKIT)).toEqual({ kind: 'quick_actions', source: 'auto' });
    expect(resolveToolbarPluginAction(MCP_ADAPTER)).toEqual({ kind: 'panel', source: 'auto' });
    expect(resolveToolbarPluginAction(WEB_SEARCH)).toEqual({ kind: 'toggle', source: 'auto' });
  });

  it('honors developer toolbar recommendation over auto detection', () => {
    const devEntry: ToolbarPluginSummary = {
      ...LIFEKIT,
      toolbar: { default_action: 'entry', entry_id: 'pomodoro' },
    };
    expect(resolveToolbarPluginAction(devEntry)).toEqual({
      kind: 'entry',
      entry: LIFEKIT.quick_actions[1],
      source: 'developer',
    });

    const devPanel: ToolbarPluginSummary = {
      ...LIFEKIT,
      toolbar: { default_action: 'panel' },
    };
    expect(resolveToolbarPluginAction(devPanel)).toEqual({ kind: 'panel', source: 'developer' });
  });

  it('honors user override over developer recommendation and auto detection', () => {
    const devPanel: ToolbarPluginSummary = {
      ...LIFEKIT,
      toolbar: { default_action: 'panel' },
    };
    expect(resolveToolbarPluginAction(devPanel, { mode: 'toggle' })).toEqual({
      kind: 'toggle',
      source: 'user',
    });
    expect(resolveToolbarPluginAction(devPanel, { mode: 'entry', entryId: 'weather' })).toEqual({
      kind: 'entry',
      entry: LIFEKIT.quick_actions[0],
      source: 'user',
    });
  });

  it('falls back gracefully when a user or developer preference is no longer supported', () => {
    // Stale entryId falls back cleanly without breaking click
    expect(resolveToolbarPluginAction(LIFEKIT, { mode: 'entry', entryId: 'removed_entry' })).toEqual({
      kind: 'quick_actions',
      source: 'auto',
    });
    // Panel preference on a plugin with has_panel=false falls back to toggle
    expect(resolveToolbarPluginAction(WEB_SEARCH, { mode: 'panel' })).toEqual({
      kind: 'toggle',
      source: 'auto',
    });
    // Developer quick_actions on a plugin with 0 quick actions falls back to panel
    const badDev: ToolbarPluginSummary = {
      ...MCP_ADAPTER,
      toolbar: { default_action: 'quick_actions' },
    };
    expect(resolveToolbarPluginAction(badDev)).toEqual({ kind: 'panel', source: 'auto' });
  });
});

describe('toolbar plugin override persistence', () => {
  it('persists valid overrides, drops auto and unsafe ids, and clears storage when empty', () => {
    persistToolbarPluginOverrides({
      lifekit: { mode: 'entry', entryId: 'weather' },
      web_search: { mode: 'auto' },
      _hidden: { mode: 'toggle' },
    });
    expect(readStoredToolbarPluginOverrides()).toEqual({
      lifekit: { mode: 'entry', entryId: 'weather' },
    });

    persistToolbarPluginOverrides({});
    expect(window.localStorage.getItem(COMPACT_TOOLBAR_PLUGIN_MODES_STORAGE_KEY)).toBeNull();
  });
});

describe('toolbar plugin proxy requests and CSRF retry', () => {
  it('fetches normalized toolbar plugins without trailing slash', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      expect(url).toContain('/api/agent/user_plugin/toolbar_plugins');
      expect(url).not.toContain('/toolbar_plugins/');
      return new Response(JSON.stringify({
        success: true,
        nekopower_enabled: true,
        plugins: [LIFEKIT, { id: '_internal', name: 'Hidden' }],
      }), { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const catalog = await fetchToolbarPlugins({ locale: 'zh-CN', lanlanName: 'Xiao8' });
    expect(catalog?.nekopowerEnabled).toBe(true);
    expect(catalog?.plugins.map(p => p.id)).toEqual(['lifekit']);
  });

  it('refreshes CSRF token and retries once on 403 csrf_validation_failed', async () => {
    let tokenCalls = 0;
    const refreshToken = vi.fn(async () => { tokenCalls += 1; });
    (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity = {
      getMutationHeaders: async () => ({ 'X-CSRF-Token': tokenCalls === 0 ? 'stale-tok' : 'fresh-tok' }),
      refreshToken,
    };

    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      if (headers['X-CSRF-Token'] === 'stale-tok') {
        return new Response(JSON.stringify({ error_code: 'csrf_validation_failed' }), { status: 403 });
      }
      return new Response(JSON.stringify({
        success: true,
        run_id: 'run-1',
        status: 'succeeded',
        summary: 'Sunny 24°C',
      }), { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const res = await runToolbarPluginQuickAction('lifekit', 'weather');
    expect(refreshToken).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(res).toEqual({
      ok: true,
      status: 'succeeded',
      runId: 'run-1',
      summary: 'Sunny 24°C',
    });
  });

  it('handles 202 pending, backend code errors (nekopower_disabled/plugin_not_running), toggle, and enableNekoPowerMaster', async () => {
    (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity = {
      getMutationHeaders: async () => ({ 'X-CSRF-Token': 'tok-1' }),
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/run/slow')) {
        return new Response(JSON.stringify({ success: true, run_id: 'r2', pending: true }), { status: 202 });
      }
      if (url.includes('/run/stopped')) {
        return new Response(JSON.stringify({
          success: false,
          code: 'plugin_not_running',
          error: 'Plugin is stopped',
        }), { status: 409 });
      }
      if (url.includes('/toggle')) {
        return new Response(JSON.stringify({
          success: true,
          plugin_id: 'web_search',
          enabled: true,
          status: 'running',
        }), { status: 200 });
      }
      if (url === '/api/agent/flags') {
        return new Response(JSON.stringify({ success: true }), { status: 200 });
      }
      // Match main_routers/agent_router.py contract: error code is returned under `code`.
      return new Response(JSON.stringify({
        success: false,
        code: 'nekopower_disabled',
        error: 'NekoPower disabled',
      }), { status: 409 });
    });
    vi.stubGlobal('fetch', fetchMock);

    expect(await runToolbarPluginQuickAction('lifekit', 'slow')).toEqual({
      ok: true,
      status: 'pending',
      runId: 'r2',
      summary: '',
    });
    expect(await runToolbarPluginQuickAction('lifekit', 'stopped')).toMatchObject({
      ok: false,
      statusCode: 409,
      errorCode: 'plugin_not_running',
    });
    expect(await runToolbarPluginQuickAction('lifekit', 'blocked')).toMatchObject({
      ok: false,
      statusCode: 409,
      errorCode: 'nekopower_disabled',
    });
    expect(await toggleToolbarPlugin('web_search', true)).toEqual({
      ok: true,
      pluginId: 'web_search',
      enabled: true,
      status: 'running',
    });
    expect(await enableNekoPowerMaster({ lanlanName: 'Xiao8' })).toEqual({ ok: true });
  });

  it('reads backend `code` field on toggle errors and blocks cross-origin framed mutations', async () => {
    (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity = {
      getMutationHeaders: async () => ({ 'X-CSRF-Token': 'tok-1' }),
    };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      success: false,
      code: 'nekopower_disabled',
      error: 'NekoPower is disabled',
    }), { status: 409 }));
    vi.stubGlobal('fetch', fetchMock);

    expect(await toggleToolbarPlugin('web_search', true)).toMatchObject({
      ok: false,
      statusCode: 409,
      errorCode: 'nekopower_disabled',
    });

    // Simulate cross-origin framing (accessing window.top.location throws SecurityError).
    const topDescriptor = Object.getOwnPropertyDescriptor(window, 'top');
    const crossOriginTop = {
      get location() {
        throw new DOMException('Blocked cross-origin frame access', 'SecurityError');
      },
    };
    Object.defineProperty(window, 'top', { configurable: true, get: () => crossOriginTop });
    try {
      fetchMock.mockClear();
      expect(await toggleToolbarPlugin('web_search', true)).toMatchObject({
        ok: false,
        statusCode: 403,
        errorCode: 'framed_context_blocked',
      });
      expect(await runToolbarPluginQuickAction('lifekit', 'weather')).toMatchObject({
        ok: false,
        statusCode: 403,
        errorCode: 'framed_context_blocked',
      });
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      if (topDescriptor) {
        Object.defineProperty(window, 'top', topDescriptor);
      }
    }
  });
});
