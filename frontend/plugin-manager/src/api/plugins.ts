/**
 * 插件相关 API
 */
import { del, get, post, put } from './index'
import type { AxiosRequestConfig } from 'axios'
import type { ErrorDisplayRequestConfig } from '@/utils/request'
import { PLUGIN_LIFECYCLE_TIMEOUT, PLUGIN_RELOAD_ALL_TIMEOUT } from '@/utils/constants'
import { setPendingReload } from '@/utils/pendingReload'
import type {
  PluginMeta,
  PluginStatusData,
  PluginHealth,
  PluginMessage,
  PluginUiInfo,
  PluginUiContext,
  PluginUiSurface,
  PluginUiWarning,
} from '@/types/api'

/** The bounded projection used by the plugin list. The API deliberately keeps
 * the small entry/dependency records needed by qualifiers and cards while
 * omitting the full input schemas and other detail-only metadata. */
export type PluginListSummary = Omit<PluginMeta, 'input_schema'> & {
  entry_count?: number
  dependency_count?: number
  has_input_schema?: boolean
}

export type PluginListResponse<T = PluginMeta> = { plugins: T[]; message: string }

/**
 * 获取插件列表
 */
export function getPlugins(
  locale?: string,
  config?: AxiosRequestConfig & { preserveMessagesOn404?: boolean },
): Promise<PluginListResponse<PluginMeta>> {
  if (typeof URLSearchParams !== 'undefined' && config?.params instanceof URLSearchParams) {
    const params = new URLSearchParams(config.params)
    if (locale) params.set('locale', locale)
    return get('/plugins', {
      ...(config || {}),
      params,
    })
  }

  const params = {
    ...(config?.params || {}),
    ...(locale ? { locale } : {}),
  }
  return get('/plugins', {
    ...(config || {}),
    params,
  })
}

export function getPluginSummaries(
  locale?: string,
  config?: AxiosRequestConfig & { preserveMessagesOn404?: boolean },
): Promise<PluginListResponse<PluginListSummary>> {
  const params = config?.params instanceof URLSearchParams
    ? new URLSearchParams(config.params)
    : { ...(config?.params || {}) }
  if (locale) {
    if (params instanceof URLSearchParams) params.set('locale', locale)
    else (params as Record<string, unknown>).locale = locale
  }
  if (params instanceof URLSearchParams) params.set('summary', 'true')
  else (params as Record<string, unknown>).summary = true
  return get('/plugins', { ...(config || {}), params })
}

export async function getPlugin(
  pluginId: string,
  locale?: string,
  config?: ErrorDisplayRequestConfig,
): Promise<PluginMeta> {
  const safeId = encodeURIComponent(pluginId)
  const response = await get<{ plugin?: PluginMeta } | PluginMeta>(
    `/plugins/${safeId}`,
    locale ? { ...config, params: { ...config?.params, locale } } : config,
  )
  return (response && typeof response === 'object' && 'plugin' in response
    ? response.plugin
    : response) as PluginMeta
}

/**
 * 刷新插件注册表
 */
export function refreshPluginsRegistry(config?: AxiosRequestConfig & { preserveMessagesOn404?: boolean }): Promise<{
  success: boolean
  added: string[]
  updated: string[]
  removed: string[]
  removed_running: string[]
  unchanged: string[]
  failed: Array<{ plugin_id: string; config_path: string; error: string }>
  scanned_count: number
}> {
  return post('/plugins/refresh', undefined, config)
}

/**
 * 获取插件状态
 */
export function getPluginStatus(pluginId?: string): Promise<PluginStatusData | { plugins: Record<string, PluginStatusData> }> {
  const url = pluginId ? `/plugin/status?plugin_id=${encodeURIComponent(pluginId)}` : '/plugin/status'
  return get(url)
}

/**
 * 获取插件健康状态
 */
export function getPluginHealth(pluginId: string): Promise<PluginHealth> {
  const safeId = encodeURIComponent(pluginId)
  return get(`/plugin/${safeId}/health`)
}

/**
 * 启动插件
 */
export function startPlugin(
  pluginId: string
): Promise<{ success: boolean; plugin_id: string; message: string; already_running?: boolean }> {
  const safeId = encodeURIComponent(pluginId)
  return post(`/plugin/${safeId}/start`, undefined, {
    timeout: PLUGIN_LIFECYCLE_TIMEOUT,
    timeoutErrorMessageKey: 'messages.pluginLifecycleTimeout',
  })
}

/**
 * 停止插件
 */
export function stopPlugin(pluginId: string): Promise<{ success: boolean; plugin_id: string; message: string }> {
  const safeId = encodeURIComponent(pluginId)
  return post(`/plugin/${safeId}/stop`)
}

/**
 * 设置插件是否随宿主自动启动（只写偏好，不启停进程）
 */
export function setPluginAutoStart(
  pluginId: string,
  autoStart: boolean,
): Promise<{ success: boolean; plugin_id: string; auto_start: boolean; message: string }> {
  const safeId = encodeURIComponent(pluginId)
  return put(`/plugin/${safeId}/auto-start`, { auto_start: autoStart })
}

/**
 * 重载插件
 */
export function reloadPlugin(pluginId: string): Promise<{ success: boolean; plugin_id: string; message: string }> {
  const safeId = encodeURIComponent(pluginId)
  return post(`/plugin/${safeId}/reload`, undefined, {
    timeout: PLUGIN_LIFECYCLE_TIMEOUT,
    timeoutErrorMessageKey: 'messages.pluginLifecycleTimeout',
  })
}

/**
 * 重载所有插件（批量 API，后端按依赖顺序启动）
 */
export function reloadAllPlugins(): Promise<{
  success: boolean
  reloaded: string[]
  failed: { plugin_id: string; error: string }[]
  skipped: string[]
  message: string
}> {
  return post('/plugins/reload', undefined, {
    timeout: PLUGIN_RELOAD_ALL_TIMEOUT,
  })
}

/**
 * 删除插件目录并刷新注册表
 */
export interface DeletePluginResult {
  success: boolean
  plugin_id: string
  plugin_dir: string
  deleted_from_disk: boolean
  restored_builtin: boolean
  restored_builtin_started: boolean
  restored_builtin_restart_error: {
    code: string
    message: string
    error_type: string
  } | null
  /**
   * Set when the permission records could not be read, so the grants were not
   * cleared. ``message`` is untranslated diagnostic text; the UI shows its own
   * localized notice instead.
   */
  permission_warning?: {
    code: string
    message: string
  } | null
  message: string
}

export async function deletePlugin(pluginId: string): Promise<DeletePluginResult> {
  const safeId = encodeURIComponent(pluginId)
  const result = await del<DeletePluginResult>(`/plugin/${safeId}`)
  // Uninstalling removes the profiles, and a restored built-in or later reinstall under
  // the same id starts from the resolved configuration, so nothing is left to apply.
  setPendingReload(pluginId, false)
  return result
}

/**
 * 获取插件消息
 */
export function getPluginMessages(params?: {
  plugin_id?: string
  max_count?: number
  priority_min?: number
}): Promise<{ messages: PluginMessage[]; count: number; time: string }> {
  return get('/plugin/messages', { params })
}

function normalizeSurface(raw: any, fallbackKind: PluginUiSurface['kind'] = 'panel'): PluginUiSurface | null {
  if (!raw || typeof raw !== 'object') return null
  const id = typeof raw.id === 'string' && raw.id.trim() ? raw.id.trim() : 'main'
  const kind = raw.kind === 'guide' || raw.kind === 'docs' || raw.kind === 'panel' ? raw.kind : fallbackKind
  const mode = raw.mode === 'hosted-tsx' || raw.mode === 'markdown' || raw.mode === 'auto' || raw.mode === 'static' || raw.mode === 'service'
    ? raw.mode
    : 'static'
  return {
    id,
    kind,
    mode,
    title: typeof raw.title === 'string' ? raw.title : undefined,
    entry: typeof raw.entry === 'string' ? raw.entry : undefined,
    url: typeof raw.url === 'string' ? raw.url : undefined,
    ui_path: typeof raw.ui_path === 'string' ? raw.ui_path : undefined,
    open_in: raw.open_in === 'new_tab' || raw.open_in === 'same_tab' || raw.open_in === 'iframe' ? raw.open_in : undefined,
    context: typeof raw.context === 'string' ? raw.context : undefined,
    permissions: Array.isArray(raw.permissions) ? raw.permissions.filter((item: unknown) => typeof item === 'string') : undefined,
    available: typeof raw.available === 'boolean' ? raw.available : undefined,
    legacy_static_compat: raw.legacy_static_compat === true,
  }
}

/**
 * 获取插件 UI surface 列表。优先使用未来统一 /surfaces 接口，
 * 当前后端未实现时回退到现有 /ui-info，把 static UI 归一化为 panel surface。
 */
export async function getPluginUiSurfaces(pluginId: string, locale?: string): Promise<PluginUiSurface[]> {
  const result = await getPluginUiSurfaceInfo(pluginId, locale)
  return result.surfaces
}

export async function getPluginUiSurfaceInfo(pluginId: string, locale?: string, config?: ErrorDisplayRequestConfig): Promise<{
  surfaces: PluginUiSurface[]
  warnings: PluginUiWarning[]
}> {
  const safeId = encodeURIComponent(pluginId)
  try {
    const response = await get<{ surfaces?: any[]; warnings?: any[] } | any[]>(
      `/plugin/${safeId}/surfaces`,
      locale ? { ...config, params: { ...config?.params, locale } } : config,
    )
    const rawSurfaces = Array.isArray(response) ? response : response?.surfaces
    const rawWarnings = Array.isArray(response) ? [] : response?.warnings
    if (Array.isArray(rawSurfaces)) {
      return {
        surfaces: rawSurfaces
        .map((surface) => normalizeSurface(surface))
          .filter((surface): surface is PluginUiSurface => !!surface),
        warnings: Array.isArray(rawWarnings)
          ? rawWarnings
            .filter((warning) => warning && typeof warning === 'object')
            .map((warning) => ({
              path: typeof warning.path === 'string' ? warning.path : 'plugin.ui',
              code: typeof warning.code === 'string' ? warning.code : 'ui_manifest_warning',
              message: typeof warning.message === 'string' ? warning.message : 'UI manifest warning',
            }))
          : [],
      }
    }
  } catch (caught: any) {
    const status = caught?.response?.status
    if (status !== 404 && status !== 405) {
      throw caught
    }
    // Older plugin servers expose only /ui-info; fall through to compatibility mode.
  }

  // LEGACY_STATIC_UI_COMPAT:
  // Existing plugins expose static/index.html through /plugin/{id}/ui-info.
  // Keep this fallback until backend surfaces normalize it as:
  // [[plugin.ui.panel]] mode = "static", entry = "static/index.html".
  try {
    const info = await get<PluginUiInfo>(`/plugin/${safeId}/ui-info`, config)
    if (!info?.has_ui) {
      return { surfaces: [], warnings: [] }
    }
    return {
      surfaces: [{
        id: 'main',
        kind: 'panel',
        mode: 'static',
        title: undefined,
        entry: 'static/index.html',
        url: info.ui_path || `/plugin/${safeId}/ui/`,
        ui_path: info.ui_path || `/plugin/${safeId}/ui/`,
        open_in: 'iframe',
        available: true,
        legacy_static_compat: true,
      }],
      warnings: [],
    }
  } catch (caught: any) {
    const status = caught?.response?.status
    if (status === 404) {
      return { surfaces: [], warnings: [] }
    }
    throw caught
  }
}

export function getPluginHostedSurfaceSource(pluginId: string, params: {
  kind: PluginUiSurface['kind']
  id: string
  locale?: string
}, config?: ErrorDisplayRequestConfig): Promise<{
  plugin_id: string
  kind: string
  surface_id: string
  mode: string
  entry: string
  /** The file actually served (e.g. a localized `ui/panel.zh-TW.tsx`), relative to the plugin root. */
  source_path?: string
  source: string
  dependencies?: Array<{ path: string; source: string }>
  source_locale?: string
  translations?: Record<string, Record<string, string>>
  warnings?: PluginUiWarning[]
}> {
  const safeId = encodeURIComponent(pluginId)
  return get(`/plugin/${safeId}/hosted-ui/source`, {
    ...config,
    params: {
      kind: params.kind,
      id: params.id,
      locale: params.locale,
    },
  })
}

export function getPluginHostedSurfaceContext(pluginId: string, params: {
  kind: PluginUiSurface['kind']
  id: string
  locale?: string
}, config?: ErrorDisplayRequestConfig): Promise<PluginUiContext> {
  const safeId = encodeURIComponent(pluginId)
  return get(`/plugin/${safeId}/hosted-ui/context`, {
    ...config,
    params: {
      kind: params.kind,
      id: params.id,
      locale: params.locale,
    },
  })
}

export function callPluginHostedSurfaceAction(pluginId: string, actionId: string, args?: Record<string, any>, surface?: {
  kind: PluginUiSurface['kind']
  id: string
  locale?: string
  timeoutMs?: number
  signal?: AbortSignal
  /** True only when the request originates from a user action in the hosted iframe. */
  userInitiated?: boolean
}): Promise<{
  plugin_id: string
  action_id: string
  result: any
}> {
  const safeId = encodeURIComponent(pluginId)
  const safeActionId = encodeURIComponent(actionId)
  const requestedTimeoutMs = Number(surface?.timeoutMs)
  const timeoutMs = Number.isFinite(requestedTimeoutMs) && requestedTimeoutMs > 0 ? requestedTimeoutMs : undefined
  // Initial hosted-panel calls may probe actions while a manual-start plugin
  // is stopped. Suppress only that expected response; all other failures keep
  // the standard global error handling.
  const requestConfig = {
    suppressPluginNotRunningMessage: !surface?.userInitiated,
    ...(timeoutMs ? { timeout: timeoutMs } : {}),
    ...(surface?.signal ? { signal: surface.signal } : {}),
  }
  return post(`/plugin/${safeId}/hosted-ui/action/${safeActionId}`, {
    args: args || {},
    kind: surface?.kind,
    surface_id: surface?.id,
    locale: surface?.locale,
    timeout_ms: timeoutMs,
  }, requestConfig)
}

export type ParsedHostedDocument = {
  name: string
  sourceType: 'pdf' | 'docx'
  mime: string
  originalSize: number
  chars: number
  encoding: string
  truncated: boolean
  content: string
  meta?: Record<string, any>
}

/** Upload one document for transient text extraction. The original file is not persisted. */
export function parseHostedDocument(file: File, options?: {
  timeoutMs?: number
  signal?: AbortSignal
}): Promise<{ ok: boolean; document: ParsedHostedDocument }> {
  const form = new FormData()
  form.append('file', file, file.name)
  const requestedTimeoutMs = Number(options?.timeoutMs)
  const timeoutMs = Number.isFinite(requestedTimeoutMs) && requestedTimeoutMs > 0 ? requestedTimeoutMs : undefined
  return post('/api/documents/parse', form, {
    ...(timeoutMs ? { timeout: timeoutMs } : {}),
    ...(options?.signal ? { signal: options.signal } : {}),
  })
}

/**
 * 获取服务器信息（包括SDK版本）
 */
export function getServerInfo(): Promise<{
  sdk_version: string
  plugins_count: number
  time: string
}> {
  return get('/server/info')
}

/** One package of a plugin's uv.lock install plan; size in bytes (null when the lock has none). */
export interface PythonDependencyPackage {
  name: string
  version: string
  size: number | null
}

export type PythonDependencyTaskState =
  | 'planning'
  | 'awaiting_confirmation'
  | 'installing'
  | 'completed'
  | 'failed'

export interface PythonDependencyStatus {
  plugin_id: string
  /** null when no install task exists for the plugin in this server process. */
  state: PythonDependencyTaskState | null
  /** Whether the plugin still needs its uv.lock dependencies installed (read from disk). */
  pending: boolean
  phase?: string | null
  lock_sha256?: string | null
  packages?: PythonDependencyPackage[]
  total_size?: number
  size_complete?: boolean
  error_code?: string | null
  error_detail?: string | null
}

/** Whether a plugin needs its uv.lock dependencies, and the install task if any. */
export function getPythonDependencies(
  pluginId: string,
  config?: ErrorDisplayRequestConfig,
): Promise<PythonDependencyStatus> {
  return get(`/plugin/${encodeURIComponent(pluginId)}/python-dependencies`, config)
}

/**
 * Plan the install (no lock digest) or run it for the plan the user confirmed.
 * Also the retry after a failure. Poll getPythonDependencies for progress.
 */
export function requestPythonDependencyInstall(
  pluginId: string,
  confirmLockSha256?: string | null,
): Promise<PythonDependencyStatus> {
  return post(`/plugin/${encodeURIComponent(pluginId)}/python-dependencies`, {
    confirm_lock_sha256: confirmLockSha256 ?? null,
  })
}
