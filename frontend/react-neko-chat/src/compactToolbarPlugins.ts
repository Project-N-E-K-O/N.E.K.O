// 紧凑聊天条的 NekoPower 插件能力解析、用户点击模式覆写持久化与 CSRF 代理请求。
//
// 三层点击行为优先级：用户本机覆写（localStorage）> 开发者推荐（plugin.toml [plugin.toolbar]）> 按插件能力自动判断。
// 自动判断规则：有零必填参数 quick_actions → 快捷面板；否则有独立面板 has_panel → 直开插件页；否则纯后台启停开关。
import { isSafeToolbarPluginId } from './compactToolbarItems';

export type ToolbarPluginActionMode = 'auto' | 'quick_actions' | 'entry' | 'panel' | 'toggle';

export type ToolbarPluginDeveloperConfig = {
  default_action?: ToolbarPluginActionMode;
  entry_id?: string;
  motif?: string;
};

export type ToolbarQuickAction = {
  id: string;
  name: string;
  description: string;
  priority: number;
  icon?: string;
};

export type ToolbarPluginSummary = {
  id: string;
  name: string;
  description: string;
  short_description: string;
  status: string;
  has_panel: boolean;
  in_development: boolean;
  toolbar: ToolbarPluginDeveloperConfig | null;
  quick_actions: ToolbarQuickAction[];
};

export type ToolbarPluginOverride = {
  mode: ToolbarPluginActionMode;
  entryId?: string;
};

export type ToolbarPluginResolutionSource = 'user' | 'developer' | 'auto';

export type ResolvedToolbarPluginAction =
  | { kind: 'quick_actions'; source: ToolbarPluginResolutionSource }
  | { kind: 'entry'; entry: ToolbarQuickAction; source: ToolbarPluginResolutionSource }
  | { kind: 'panel'; source: ToolbarPluginResolutionSource }
  | { kind: 'toggle'; source: ToolbarPluginResolutionSource };

export type ToolbarPluginCatalogResponse = {
  success: boolean;
  nekopowerEnabled: boolean;
  plugins: ToolbarPluginSummary[];
};

export type ToolbarQuickActionRunResult =
  | { ok: true; status: 'succeeded'; runId: string; summary: string }
  | { ok: true; status: 'pending'; runId: string; summary: string }
  | {
    ok: false;
    statusCode: number;
    errorCode: string;
    message: string;
    runId?: string;
    outcomeUnknown?: boolean;
  };

export type ToolbarPluginToggleResult =
  | { ok: true; pluginId: string; enabled: boolean; status: string }
  | { ok: false; statusCode: number; errorCode: string; message: string };

export type EnableNekoPowerResult =
  | { ok: true }
  | { ok: false; statusCode: number; errorCode: string; message: string };

export const COMPACT_TOOLBAR_PLUGIN_MODES_STORAGE_KEY = 'neko.reactChatWindow.compactToolbarPluginModes';

const VALID_MODES = new Set<string>(['auto', 'quick_actions', 'entry', 'panel', 'toggle']);
const SAFE_ENTRY_ID_RE = /^(?!\.+$)[A-Za-z0-9._-]{1,128}$/;
const SAFE_MOTIF_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;
const RUNNING_STATUSES = new Set<string>(['running', 'standby']);
const ATTENTION_STATUSES = new Set<string>(['dependencies_pending', 'load_failed', 'source_missing']);
const MAX_STORED_OVERRIDES = 64;

export function isPluginRunningStatus(status: string): boolean {
  return RUNNING_STATUSES.has(status);
}

export function isPluginAttentionStatus(status: string): boolean {
  return ATTENTION_STATUSES.has(status);
}

export function resolveAutoPluginAction(plugin: ToolbarPluginSummary): ResolvedToolbarPluginAction {
  if (plugin.quick_actions.length > 0) {
    return { kind: 'quick_actions', source: 'auto' };
  }
  if (plugin.has_panel) {
    return { kind: 'panel', source: 'auto' };
  }
  return { kind: 'toggle', source: 'auto' };
}

function tryResolveConfiguredAction(
  plugin: ToolbarPluginSummary,
  mode: ToolbarPluginActionMode | undefined,
  entryId: string | undefined,
  source: 'user' | 'developer',
): ResolvedToolbarPluginAction | null {
  if (!mode || mode === 'auto') return null;
  if (mode === 'quick_actions') {
    return plugin.quick_actions.length > 0 ? { kind: 'quick_actions', source } : null;
  }
  if (mode === 'entry') {
    if (plugin.quick_actions.length === 0) return null;
    const matched = entryId
      ? plugin.quick_actions.find(item => item.id === entryId)
      : plugin.quick_actions[0];
    return matched ? { kind: 'entry', entry: matched, source } : null;
  }
  if (mode === 'panel') {
    return plugin.has_panel ? { kind: 'panel', source } : null;
  }
  if (mode === 'toggle') {
    return { kind: 'toggle', source };
  }
  return null;
}

/**
 * Resolve the effective left-click action for a toolbar plugin orb.
 * Precedence: user override > developer recommendation (`plugin.toolbar`) > auto capability detection.
 * Unavailable overrides/recommendations fall back cleanly so a button never becomes a dead click.
 */
export function resolveToolbarPluginAction(
  plugin: ToolbarPluginSummary,
  override?: ToolbarPluginOverride | null,
): ResolvedToolbarPluginAction {
  if (override && override.mode !== 'auto') {
    const userChoice = tryResolveConfiguredAction(plugin, override.mode, override.entryId, 'user');
    if (userChoice) return userChoice;
  }
  const devConfig = plugin.toolbar;
  if (devConfig?.default_action && devConfig.default_action !== 'auto') {
    const devChoice = tryResolveConfiguredAction(
      plugin,
      devConfig.default_action,
      devConfig.entry_id,
      'developer',
    );
    if (devChoice) return devChoice;
  }
  return resolveAutoPluginAction(plugin);
}

/**
 * Resolve what the "auto" option actually does for this plugin (developer recommendation if valid, else capability detection).
 */
export function resolveEffectiveAutoAction(plugin: ToolbarPluginSummary): ResolvedToolbarPluginAction {
  return resolveToolbarPluginAction(plugin, null);
}

export function sanitizeToolbarPluginOverrides(value: unknown): Record<string, ToolbarPluginOverride> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  const result: Record<string, ToolbarPluginOverride> = {};
  let count = 0;
  for (const [pluginId, raw] of Object.entries(value as Record<string, unknown>)) {
    if (count >= MAX_STORED_OVERRIDES) break;
    if (!isSafeToolbarPluginId(pluginId)) continue;
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue;
    const record = raw as Record<string, unknown>;
    const mode = typeof record.mode === 'string' && VALID_MODES.has(record.mode)
      ? (record.mode as ToolbarPluginActionMode)
      : null;
    if (!mode || mode === 'auto') continue;
    const entryId = typeof record.entryId === 'string' && SAFE_ENTRY_ID_RE.test(record.entryId)
      ? record.entryId
      : undefined;
    result[pluginId] = mode === 'entry' && entryId ? { mode, entryId } : { mode };
    count += 1;
  }
  return result;
}

export function readStoredToolbarPluginOverrides(): Record<string, ToolbarPluginOverride> {
  if (typeof window === 'undefined') return {};
  try {
    const raw = window.localStorage?.getItem(COMPACT_TOOLBAR_PLUGIN_MODES_STORAGE_KEY);
    if (!raw) return {};
    return sanitizeToolbarPluginOverrides(JSON.parse(raw));
  } catch {
    return {};
  }
}

export function persistToolbarPluginOverrides(overrides: Readonly<Record<string, ToolbarPluginOverride>>): void {
  if (typeof window === 'undefined') return;
  try {
    const sanitized = sanitizeToolbarPluginOverrides(overrides);
    if (Object.keys(sanitized).length === 0) {
      window.localStorage?.removeItem(COMPACT_TOOLBAR_PLUGIN_MODES_STORAGE_KEY);
      return;
    }
    window.localStorage?.setItem(COMPACT_TOOLBAR_PLUGIN_MODES_STORAGE_KEY, JSON.stringify(sanitized));
  } catch {
    // 隐私模式或空间已满时仅保留内存态
  }
}

function normalizeQuickAction(raw: unknown): ToolbarQuickAction | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const id = typeof record.id === 'string' ? record.id.trim() : '';
  if (!SAFE_ENTRY_ID_RE.test(id)) return null;
  const name = typeof record.name === 'string' && record.name.trim() ? record.name.trim() : id;
  const description = typeof record.description === 'string' ? record.description.trim() : '';
  const priority = typeof record.priority === 'number' && Number.isFinite(record.priority)
    ? Math.trunc(record.priority)
    : 0;
  const icon = typeof record.icon === 'string' && record.icon.trim() ? record.icon.trim() : undefined;
  return icon ? { id, name, description, priority, icon } : { id, name, description, priority };
}

function normalizeToolbarConfig(raw: unknown): ToolbarPluginDeveloperConfig | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const out: ToolbarPluginDeveloperConfig = {};
  if (typeof record.default_action === 'string') {
    const action = record.default_action.trim().toLowerCase();
    if (VALID_MODES.has(action)) out.default_action = action as ToolbarPluginActionMode;
  }
  if (typeof record.entry_id === 'string') {
    const entryId = record.entry_id.trim();
    if (SAFE_ENTRY_ID_RE.test(entryId) && out.default_action === 'entry') {
      out.entry_id = entryId;
    }
  }
  if (typeof record.motif === 'string') {
    const motif = record.motif.trim().toLowerCase();
    if (SAFE_MOTIF_RE.test(motif)) out.motif = motif;
  }
  return Object.keys(out).length > 0 ? out : null;
}

export function normalizeToolbarPluginSummary(raw: unknown): ToolbarPluginSummary | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const id = typeof record.id === 'string' ? record.id.trim() : '';
  if (!isSafeToolbarPluginId(id)) return null;
  const name = typeof record.name === 'string' && record.name.trim() ? record.name.trim() : id;
  const description = typeof record.description === 'string' ? record.description.trim() : '';
  const short_description = typeof record.short_description === 'string' ? record.short_description.trim() : '';
  const status = typeof record.status === 'string' && record.status.trim() ? record.status.trim() : 'stopped';
  const quick_actions = Array.isArray(record.quick_actions)
    ? record.quick_actions.map(normalizeQuickAction).filter((item): item is ToolbarQuickAction => item !== null)
    : [];
  return {
    id,
    name,
    description,
    short_description,
    status,
    has_panel: Boolean(record.has_panel),
    in_development: Boolean(record.in_development),
    toolbar: normalizeToolbarConfig(record.toolbar),
    quick_actions,
  };
}

export function getCurrentToolbarLocale(): string {
  if (typeof window === 'undefined') return '';
  const w = window as unknown as {
    getCurrentLocale?: () => unknown;
    i18next?: { resolvedLanguage?: unknown; language?: unknown };
  };
  try {
    if (typeof w.getCurrentLocale === 'function') {
      const loc = w.getCurrentLocale();
      if (typeof loc === 'string' && loc.trim()) return loc.trim();
    }
  } catch { /* ignore */ }
  const i18nLang = w.i18next?.resolvedLanguage ?? w.i18next?.language;
  if (typeof i18nLang === 'string' && i18nLang.trim()) return i18nLang.trim();
  const docLang = document.documentElement?.lang;
  return typeof docLang === 'string' && docLang.trim() ? docLang.trim() : '';
}

type LocalMutationSecurityGlobal = {
  getMutationHeaders?: () => Promise<Record<string, string>> | Record<string, string>;
  refreshToken?: () => Promise<unknown>;
};

let cachedFallbackCsrfToken = '';

export function resetCachedToolbarCsrfTokenForTest(): void {
  cachedFallbackCsrfToken = '';
}

/**
 * Defense-in-depth against clickjacking: reject toolbar plugin mutations when
 * rendered inside a cross-origin iframe (pairs with server-side frame-ancestors 'self').
 */
export function isCrossOriginFramed(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    if (window.top === window.self) return false;
    const topOrigin = window.top?.location?.origin;
    const selfOrigin = window.location?.origin;
    return !topOrigin || !selfOrigin || topOrigin === 'null' || topOrigin !== selfOrigin;
  } catch {
    return true;
  }
}

function extractApiErrorCode(payload: Record<string, unknown>, status: number): string {
  const candidates: unknown[] = [payload.code, payload.error_code];
  const detail = payload.detail;
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const detailRec = detail as Record<string, unknown>;
    candidates.push(detailRec.code, detailRec.error_code);
  }
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) {
      return candidate.trim();
    }
  }
  return `http_${status}`;
}

function extractApiErrorMessage(payload: Record<string, unknown>): string {
  const candidates: unknown[] = [payload.error, payload.message];
  const detail = payload.detail;
  if (typeof detail === 'string') {
    candidates.push(detail);
  } else if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const detailRec = detail as Record<string, unknown>;
    candidates.push(detailRec.detail, detailRec.error, detailRec.message);
  }
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) {
      return candidate.trim();
    }
  }
  return '';
}

async function resolveMutationCsrfHeaders(forceRefresh: boolean): Promise<Record<string, string>> {
  const security = typeof window !== 'undefined'
    ? (window as unknown as { nekoLocalMutationSecurity?: LocalMutationSecurityGlobal }).nekoLocalMutationSecurity
    : undefined;
  try {
    if (security && typeof security.getMutationHeaders === 'function') {
      if (forceRefresh && typeof security.refreshToken === 'function') {
        await security.refreshToken();
      }
      const headers = await security.getMutationHeaders();
      if (headers && typeof headers === 'object') {
        if (typeof headers['X-CSRF-Token'] === 'string' && headers['X-CSRF-Token']) {
          cachedFallbackCsrfToken = headers['X-CSRF-Token'];
        }
        return headers;
      }
    }
  } catch { /* fall back to page_config */ }
  if (forceRefresh) cachedFallbackCsrfToken = '';
  if (cachedFallbackCsrfToken) {
    return { 'X-CSRF-Token': cachedFallbackCsrfToken };
  }
  try {
    const resp = await fetch('/api/config/page_config', { cache: 'no-store' });
    const cfg = resp.ok ? await resp.json() as Record<string, unknown> : null;
    const token = cfg && typeof cfg.autostart_csrf_token === 'string' ? cfg.autostart_csrf_token : '';
    if (token) {
      cachedFallbackCsrfToken = token;
      return { 'X-CSRF-Token': token };
    }
  } catch { /* guarded POST will surface rejection */ }
  return {};
}

async function toolbarMutationFetch(url: string, init: RequestInit): Promise<Response> {
  const send = async (forceRefresh: boolean) => {
    const csrfHeaders = await resolveMutationCsrfHeaders(forceRefresh);
    const mergedHeaders = {
      ...(init.headers as Record<string, string> | undefined),
      ...csrfHeaders,
    };
    return fetch(url, { ...init, headers: mergedHeaders });
  };
  const response = await send(false);
  if (response.status !== 403 || typeof response.clone !== 'function') return response;
  try {
    const body = await response.clone().json() as Record<string, unknown>;
    if (!body || body.error_code !== 'csrf_validation_failed') return response;
  } catch {
    return response;
  }
  return send(true);
}

export async function fetchToolbarPlugins(options?: {
  locale?: string;
  lanlanName?: string;
  signal?: AbortSignal;
}): Promise<ToolbarPluginCatalogResponse | null> {
  const params = new URLSearchParams();
  const locale = options?.locale ?? getCurrentToolbarLocale();
  if (locale) params.set('locale', locale);
  if (options?.lanlanName) params.set('lanlan_name', options.lanlanName);
  const query = params.toString();
  const url = query
    ? `/api/agent/user_plugin/toolbar_plugins?${query}`
    : '/api/agent/user_plugin/toolbar_plugins';
  try {
    const response = await fetch(url, { cache: 'no-store', signal: options?.signal });
    if (!response.ok) return null;
    const data = await response.json() as Record<string, unknown>;
    if (!data || !Array.isArray(data.plugins)) return null;
    const plugins = data.plugins
      .map(normalizeToolbarPluginSummary)
      .filter((item): item is ToolbarPluginSummary => item !== null);
    return {
      success: Boolean(data.success),
      nekopowerEnabled: data.nekopower_enabled !== false,
      plugins,
    };
  } catch {
    return null;
  }
}

export async function runToolbarPluginQuickAction(
  pluginId: string,
  entryId: string,
  options?: { lanlanName?: string },
): Promise<ToolbarQuickActionRunResult> {
  if (isCrossOriginFramed()) {
    return { ok: false, statusCode: 403, errorCode: 'framed_context_blocked', message: '' };
  }
  const url = `/api/agent/user_plugin/plugins/${encodeURIComponent(pluginId)}/run/${encodeURIComponent(entryId)}`;
  const body = options?.lanlanName ? { lanlan_name: options.lanlanName } : {};
  try {
    const response = await toolbarMutationFetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
    const runId = typeof payload.run_id === 'string' ? payload.run_id : '';
    const summary = typeof payload.summary === 'string' ? payload.summary.trim() : '';
    if (response.status === 202 || payload.pending === true) {
      return { ok: true, status: 'pending', runId, summary };
    }
    if (response.ok && payload.success !== false) {
      return { ok: true, status: 'succeeded', runId, summary };
    }
    const errorCode = extractApiErrorCode(payload, response.status);
    const message = extractApiErrorMessage(payload);
    return {
      ok: false,
      statusCode: response.status,
      errorCode,
      message,
      ...(runId ? { runId } : null),
      ...(payload.outcome_unknown === true ? { outcomeUnknown: true } : null),
    };
  } catch (err) {
    return {
      ok: false,
      statusCode: 0,
      errorCode: 'network_error',
      message: err instanceof Error ? err.message : '',
    };
  }
}

export async function toggleToolbarPlugin(
  pluginId: string,
  enabled: boolean,
  options?: { lanlanName?: string },
): Promise<ToolbarPluginToggleResult> {
  if (isCrossOriginFramed()) {
    return { ok: false, statusCode: 403, errorCode: 'framed_context_blocked', message: '' };
  }
  const url = `/api/agent/user_plugin/plugins/${encodeURIComponent(pluginId)}/toggle`;
  const body: Record<string, unknown> = { enabled };
  if (options?.lanlanName) body.lanlan_name = options.lanlanName;
  try {
    const response = await toolbarMutationFetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
    if (response.ok && payload.success !== false) {
      return {
        ok: true,
        pluginId: typeof payload.plugin_id === 'string' ? payload.plugin_id : pluginId,
        enabled: typeof payload.enabled === 'boolean' ? payload.enabled : enabled,
        status: typeof payload.status === 'string' ? payload.status : (enabled ? 'running' : 'stopped'),
      };
    }
    const errorCode = extractApiErrorCode(payload, response.status);
    const message = extractApiErrorMessage(payload);
    return { ok: false, statusCode: response.status, errorCode, message };
  } catch (err) {
    return {
      ok: false,
      statusCode: 0,
      errorCode: 'network_error',
      message: err instanceof Error ? err.message : '',
    };
  }
}

export async function enableNekoPowerMaster(options?: { lanlanName?: string }): Promise<EnableNekoPowerResult> {
  if (isCrossOriginFramed()) {
    return { ok: false, statusCode: 403, errorCode: 'framed_context_blocked', message: '' };
  }
  const body: Record<string, unknown> = {
    flags: {
      agent_enabled: true,
      user_plugin_enabled: true,
    },
  };
  if (options?.lanlanName) body.lanlan_name = options.lanlanName;
  try {
    const response = await toolbarMutationFetch('/api/agent/flags', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
    if (response.ok && payload.success !== false) {
      try {
        (window as unknown as { checkAndToggleTaskHUD?: () => void }).checkAndToggleTaskHUD?.();
      } catch { /* ignore */ }
      return { ok: true };
    }
    const errorCode = extractApiErrorCode(payload, response.status);
    const message = extractApiErrorMessage(payload);
    return { ok: false, statusCode: response.status, errorCode, message };
  } catch (err) {
    return {
      ok: false,
      statusCode: 0,
      errorCode: 'network_error',
      message: err instanceof Error ? err.message : '',
    };
  }
}
