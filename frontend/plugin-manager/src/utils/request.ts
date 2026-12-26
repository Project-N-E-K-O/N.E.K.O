/**
 * HTTP 请求封装
 */
import axios, { AxiosError as RequestAxiosError } from 'axios'
import type { AxiosInstance, InternalAxiosRequestConfig, AxiosResponse, AxiosError, AxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus'
import { API_BASE_URL, API_TIMEOUT } from './constants'
import { useConnectionStore } from '@/stores/connection'
import { i18n, messageKeyReady } from '@/i18n'
import { permissionErrorKey, readPermissionErrorFile } from './pluginPermissionErrors'

let lastNetworkErrorShownAt = 0

export type ErrorDisplayRequestConfig = AxiosRequestConfig & {
  /** Let the caller replace the generic interceptor toast with a domain message. */
  suppressErrorMessage?: boolean
  /** Suppress only the expected stopped-plugin response for panel probes. */
  suppressPluginNotRunningMessage?: boolean
  preserveMessagesOn404?: boolean
  /** i18n key used when Axios, rather than the server, times this request out. */
  timeoutErrorMessageKey?: string
  /** Internal guard: a failed CSRF request is retried at most once. */
  csrfRetryAttempted?: boolean
  /** Bootstrap errors carry caller display options but cannot retry a mutation. */
  csrfBootstrapFailed?: boolean
  /** A best-effort mutation was sent without a token because bootstrap failed. */
  csrfTokenUnavailable?: boolean
}

type HeaderBag = Record<string, unknown> & {
  delete?: (name: string) => void
  get?: (name: string) => unknown
  set?: (name: string, value: unknown) => void
}

function isFormDataPayload(data: unknown): data is FormData {
  return typeof FormData !== 'undefined' && data instanceof FormData
}

function readHeader(headers: HeaderBag, name: string): unknown {
  if (typeof headers.get === 'function') {
    const value = headers.get(name)
    if (value != null) return value
  }
  return headers[name] ?? headers[name.toLowerCase()]
}

function writeHeader(headers: HeaderBag, name: string, value: string): void {
  if (typeof headers.set === 'function') {
    headers.set(name, value)
    return
  }
  headers[name] = value
}

function deleteHeader(headers: HeaderBag, name: string): void {
  if (typeof headers.delete === 'function') {
    headers.delete(name)
    return
  }
  delete headers[name]
  delete headers[name.toLowerCase()]
}

export function stripJsonContentTypeForFormData(config: InternalAxiosRequestConfig): InternalAxiosRequestConfig {
  if (!isFormDataPayload(config.data) || !config.headers) {
    return config
  }
  const headers = config.headers as HeaderBag
  const contentType = readHeader(headers, 'Content-Type')
  if (typeof contentType === 'string' && contentType.toLowerCase().includes('application/json')) {
    deleteHeader(headers, 'Content-Type')
  }
  return config
}

function stringifyDetail(value: unknown): string {
  if (value == null) return ''
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) {
    return value
      .map((item) => stringifyDetail(item))
      .filter(Boolean)
      .join('; ')
  }
  if (typeof value === 'object') {
    const record = value as Record<string, unknown>
    if (typeof record.msg === 'string') {
      const loc = Array.isArray(record.loc) ? `${record.loc.join('.')}: ` : ''
      return `${loc}${record.msg}`.trim()
    }
    if (typeof record.message === 'string') return record.message.trim()
    if (typeof record.detail === 'string') return record.detail.trim()
    try {
      return JSON.stringify(value)
    } catch {
      return String(value)
    }
  }
  return String(value)
}

export function formatHttpError(error: unknown): string {
  const anyError = error as any
  const data = anyError?.response?.data
  const parts = [
    stringifyDetail(data?.detail),
    stringifyDetail(data?.message),
    stringifyDetail(data?.code),
    stringifyDetail(data?.details),
  ].filter(Boolean)
  if (parts[0]) return parts[0]
  return !anyError?.response && error instanceof Error ? error.message : ''
}

export function readErrorCode(error: AxiosError): string {
  const headers = error.response?.headers
  if (headers && typeof headers.get === 'function') {
    const value = headers.get('X-Error-Code')
    if (value != null) return String(value)
  }
  const headerValue = headers?.['x-error-code'] ?? headers?.['X-Error-Code']
  if (headerValue != null) return String(headerValue)
  const data = error.response?.data
  if (data && typeof data === 'object') {
    const record = data as Record<string, unknown>
    if (typeof record.code === 'string') return record.code
    if (typeof record.error_code === 'string') return record.error_code
    if (record.detail && typeof record.detail === 'object') {
      const detail = record.detail as Record<string, unknown>
      if (typeof detail.code === 'string') return detail.code
      if (typeof detail.error_code === 'string') return detail.error_code
    }
  }
  return ''
}

export function shouldSuppressPluginNotRunningMessage(error: AxiosError): boolean {
  const requested = Boolean(
    (error.config as ErrorDisplayRequestConfig | undefined)?.suppressPluginNotRunningMessage,
  )
  return requested && readErrorCode(error) === 'PLUGIN_NOT_RUNNING'
}

export function shouldSuppressErrorMessage(error: AxiosError): boolean {
  return Boolean((error.config as ErrorDisplayRequestConfig | undefined)?.suppressErrorMessage)
    || shouldSuppressPluginNotRunningMessage(error)
}

export function isRequestTimeout(error: AxiosError): boolean {
  return error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT'
}

let pendingHealthProbe: Promise<boolean> | null = null

const CSRF_TOKEN_HEADER = 'X-CSRF-Token'
/** Longest a mutation that does not require the token waits for bootstrap. */
const BEST_EFFORT_TOKEN_WAIT_MS = 2000
/** After a failed bootstrap, such mutations skip it for this long. */
const CSRF_BOOTSTRAP_RETRY_AFTER_MS = 30000
let csrfToken: string | null = null
let pendingCsrfToken: Promise<string> | null = null
let lastCsrfBootstrapFailureAt = 0

function isMutationMethod(method: unknown): boolean {
  return typeof method === 'string' && ['post', 'put', 'patch', 'delete'].includes(method.toLowerCase())
}

function requestPath(url: unknown): string {
  if (typeof url !== 'string') return ''
  try {
    return new URL(url, API_BASE_URL || 'http://localhost').pathname
  } catch {
    return url.split(/[?#]/, 1)[0] ?? ''
  }
}

/**
 * Mirrors the plugin server routes that always require the token
 * (PluginMutationGuardedRoute / require_plugin_mutation_access /
 * require_plugin_token_mutation_access): lifecycle actions and reloads,
 * plugin-cli package build/import (including legacy aliases), one plugin
 * permission decision (allow / refuse / back to undecided), a consent
 * decision (approve / deny / revoke), plugin project routes that set the
 * development state (create, register, in-development), removing a project, project Python
 * package writes (save requirements, start / cancel a task), and runtime
 * scheduler / advisory mutations (/plugin/runtime/*).
 * Without a token the server rejects these, so a failed bootstrap stops them
 * before the request (and any package body) is sent.
 * Changes under /console/ need the token as well and are left out on purpose:
 * sent without one they are refused, and the one retry waits for the full bootstrap.
 */
const PERMISSION_DECISION_PATH = /^\/plugin-permissions\/plugins\/[^/]+\/permissions\/[^/]+$/
const CONSENT_DECISION_PATH = /^\/plugin-consent\/plugins\/[^/]+$/
const PROJECT_PATH = /^\/plugin-projects\/[^/]+$/
const PROJECT_DEVELOPMENT_PATH = /^\/plugin-projects\/[^/]+\/in-development$/
const PROJECT_PACKAGE_REQUIREMENTS_PATH = /^\/plugin-projects\/[^/]+\/python-packages\/requirements$/
const PROJECT_PACKAGE_TASK_PATH = /^\/plugin-projects\/[^/]+\/python-packages\/tasks(?:\/[^/]+\/cancel)?$/

function requiresCsrfToken(config: Pick<AxiosRequestConfig, 'method' | 'url'>): boolean {
  if (!isMutationMethod(config.method)) return false
  const path = requestPath(config.url)
  const method = config.method?.toLowerCase()
  if (path.startsWith('/plugin/runtime/')) return true
  if (PERMISSION_DECISION_PATH.test(path)) return method === 'put' || method === 'delete'
  if (CONSENT_DECISION_PATH.test(path)) return method === 'post' || method === 'delete'
  if (PROJECT_DEVELOPMENT_PATH.test(path)) return method === 'put'
  if (PROJECT_PACKAGE_REQUIREMENTS_PATH.test(path)) return method === 'put'
  if (PROJECT_PACKAGE_TASK_PATH.test(path)) return method === 'post'
  if (path === '/plugin-projects/create' || path === '/plugin-projects/register') return method === 'post'
  if (method === 'delete') return /^\/plugin\/[^/]+$/.test(path) || PROJECT_PATH.test(path) || path === '/plugin-cli/upload'
  return /^\/plugin\/[^/]+\/(?:start|stop|refresh|reload)$/.test(path)
    || (method === 'put' && /^\/plugin\/[^/]+\/auto-start$/.test(path))
    || /^\/plugins\/(?:refresh|reload)$/.test(path)
    || (method === 'post'
      && /^\/plugin-cli\/(?:upload|upload-and-install|upload-and-unpack|install|unpack|build|pack)$/.test(path))
}

/**
 * Fetch the per-process mutation token once, sharing concurrent callers.
 *
 * Every mutation carries the token when it is available, so deployments that
 * set NEKO_PLUGIN_PAGE_MUTATION_REQUIRE_TOKEN keep working. Only the routes in
 * requiresCsrfToken() fail closed on a bootstrap failure; other mutations
 * (plugin-page routes, read-only POSTs) are sent without it and the server
 * decides. Shared bootstrap has its own API_TIMEOUT; lifecycle timeouts
 * apply after it.
 */
function loadCsrfToken(): Promise<string> {
  if (csrfToken) return Promise.resolve(csrfToken)
  if (pendingCsrfToken) return pendingCsrfToken

  let requestPromise: Promise<string>
  requestPromise = axios.get<{ csrf_token?: unknown }>('/security/csrf-token', {
    baseURL: API_BASE_URL,
    timeout: API_TIMEOUT,
    headers: { Accept: 'application/json' },
  }).then((response) => {
    const value = response.data?.csrf_token
    if (typeof value !== 'string' || !value) {
      throw new Error('CSRF token bootstrap response was invalid')
    }
    csrfToken = value
    return value
  }).catch((error: unknown) => {
    lastCsrfBootstrapFailureAt = Date.now()
    throw error
  }).finally(() => {
    if (pendingCsrfToken === requestPromise) pendingCsrfToken = null
  })

  pendingCsrfToken = requestPromise
  return requestPromise
}

/** Stop waiting for the shared bootstrap when the caller cancels its request. */
function untilCanceled<T>(promise: Promise<T>, signal: AxiosRequestConfig['signal']): Promise<T> {
  if (!signal) return promise
  if (signal.aborted) return Promise.reject(new axios.CanceledError())
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(new axios.CanceledError())
    signal.addEventListener?.('abort', onAbort)
    promise.then(resolve, reject).finally(() => signal.removeEventListener?.('abort', onAbort))
  })
}

/**
 * Token for a mutation that the server accepts without one by default.
 *
 * A proxy that does not forward /security/csrf-token (or a hung endpoint)
 * must not delay such requests: wait briefly, skip bootstrap for a while
 * after a failure, and return null so the request is sent without a token.
 * A slow bootstrap keeps running for later callers.
 */
function loadCsrfTokenBestEffort(): Promise<string | null> {
  if (csrfToken) return Promise.resolve(csrfToken)
  if (Date.now() - lastCsrfBootstrapFailureAt < CSRF_BOOTSTRAP_RETRY_AFTER_MS) return Promise.resolve(null)
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), BEST_EFFORT_TOKEN_WAIT_MS)
  })
  return Promise.race([loadCsrfToken().catch(() => null), timeout]).finally(() => clearTimeout(timer))
}

function isCsrfValidationFailure(error: AxiosError): boolean {
  const headers = error.response?.headers as HeaderBag | undefined
  // Cross-port frontends can read the JSON reason without expanding global
  // CORS exposed headers; same-origin callers may also use the response header.
  const data = error.response?.data as { detail?: { csrf_failure?: string } } | undefined
  return error.response?.status === 403 && readErrorCode(error) === 'csrf_validation_failed'
    && (data?.detail?.csrf_failure === 'token'
      || Boolean(headers && readHeader(headers, 'X-CSRF-Failure') === 'token'))
}

function invalidateCsrfTokenIfCurrent(config: AxiosRequestConfig | undefined): void {
  if (!csrfToken || !config?.headers) return
  const sentToken = readHeader(config.headers as HeaderBag, CSRF_TOKEN_HEADER)
  if (typeof sentToken === 'string' && sentToken === csrfToken) csrfToken = null
}

type HealthProbeResult = {
  serverHealthy: boolean
  /** Only the request that created the probe may advance the failure counter. */
  initiatedByThisRequest: boolean
}

/** Verify the server independently of the failed request, without re-entering this interceptor. */
export function probeServerHealth(): Promise<HealthProbeResult> {
  if (pendingHealthProbe) {
    return pendingHealthProbe.then((serverHealthy) => ({
      serverHealthy,
      initiatedByThisRequest: false,
    }))
  }
  const probe = axios.get('/health', {
    baseURL: API_BASE_URL,
    timeout: 5000,
  }).then((response) => response.status >= 200 && response.status < 300)
    .catch(() => false)
  pendingHealthProbe = probe
  void probe.finally(() => {
    if (pendingHealthProbe === probe) {
      pendingHealthProbe = null
    }
  })
  return probe.then((serverHealthy) => ({
    serverHealthy,
    initiatedByThisRequest: true,
  }))
}

// 创建 axios 实例
const service: AxiosInstance = axios.create({
  baseURL: API_BASE_URL,
  timeout: API_TIMEOUT,
  headers: {
    'Content-Type': 'application/json'
  }
})

// 请求拦截器
service.interceptors.request.use(
  async (config: InternalAxiosRequestConfig) => {
    if (isMutationMethod(config.method) && !requiresCsrfToken(config)) {
      // The server does not require the token here by default (changes under
      // /console/ are the exception: refused without it, then retried); send the
      // request without it and let a later token rejection explain why. A
      // retry after a token rejection means this deployment does require it,
      // so wait for the full bootstrap, ignoring the short cap and cooldown.
      const token = await untilCanceled(
        (config as ErrorDisplayRequestConfig).csrfRetryAttempted
          ? loadCsrfToken().catch(() => null)
          : loadCsrfTokenBestEffort(),
        config.signal,
      )
      if (token) {
        if (!config.headers) config.headers = {} as InternalAxiosRequestConfig['headers']
        writeHeader(config.headers as HeaderBag, CSRF_TOKEN_HEADER, token)
      } else {
        ;(config as ErrorDisplayRequestConfig).csrfTokenUnavailable = true
      }
    } else if (isMutationMethod(config.method)) {
      let token: string
      try {
        token = await untilCanceled(loadCsrfToken(), config.signal)
      } catch (cause) {
        if (axios.isCancel(cause)) throw cause
        // Token-required calls are fail-closed: the original request is never sent.
        // Bootstrap is shared by concurrent callers. Create a separate error
        // for each caller instead of mutating its shared config/display policy.
        const source = axios.isAxiosError(cause) ? cause : undefined
        const failureConfig = { ...config, csrfBootstrapFailed: true } as InternalAxiosRequestConfig
        // The protected operation has not been sent. Its domain timeout label
        // would incorrectly imply that the plugin itself timed out.
        delete (failureConfig as ErrorDisplayRequestConfig).timeoutErrorMessageKey
        const error = new RequestAxiosError(
          source?.message || i18n.global.t('messages.requestFailed'),
          source?.code,
          failureConfig,
          source?.request,
          source?.response,
        )
        error.cause = cause instanceof Error ? cause : new Error(String(cause))
        throw error
      }
      if (!config.headers) config.headers = {} as InternalAxiosRequestConfig['headers']
      writeHeader(config.headers as HeaderBag, CSRF_TOKEN_HEADER, token)
    }
    return stripJsonContentTypeForFormData(config)
  },
  (error: AxiosError) => {
    console.error('Request error:', error)
    return Promise.reject(error)
  }
)

// 响应拦截器
service.interceptors.response.use(
  (response: AxiosResponse) => {
    try {
      const connectionStore = useConnectionStore()
      connectionStore.markConnected()
    } catch (err) {
      console.debug('Connection store not available:', err)
    }
    // Axios 默认只会把 2xx 响应放到这里，直接返回 data 即可
    return response.data
  },
  async (error: AxiosError) => {
    if (axios.isCancel(error) || error.code === 'ERR_CANCELED') {
      return Promise.reject(error)
    }
    const requestConfig = error.config as ErrorDisplayRequestConfig | undefined
    if (
      isCsrfValidationFailure(error)
      && requestConfig
      && isMutationMethod(requestConfig.method)
      && !requestConfig.csrfBootstrapFailed
      && !requestConfig.csrfRetryAttempted
    ) {
      // A rotated token can invalidate an in-flight request. Retry exactly
      // once, and only discard the token that this request actually sent so a
      // newer concurrent bootstrap result cannot be clobbered.
      invalidateCsrfTokenIfCurrent(requestConfig)
      return service.request({
        ...requestConfig,
        csrfRetryAttempted: true,
      } as ErrorDisplayRequestConfig)
    }
    // 对于 404 错误，不输出错误日志（这是正常的，某些资源可能不存在）
    // 对于 401/403 错误，也不输出错误日志
    const status = error.response?.status
    const suppressErrorMessage = shouldSuppressErrorMessage(error)
    if (!suppressErrorMessage && status !== 404 && status !== 401 && status !== 403) {
      console.error('Response error:', error)
    }

    let message = i18n.global.t('messages.requestFailed')
    let permissionMessageKey: string | null = null
    let permissionMessageParams: Record<string, string> | undefined
    let confirmedDisconnected = false

    // A failed token bootstrap (404 from a proxy without the route, 403,
    // invalid body) is not the original operation's status: say so instead
    // of the generic or silent 403/404 handling. Timeouts keep their message.
    // Only a token rejection points at the bootstrap; an Origin rejection does not.
    const tokenRejectedAfterBootstrapFailure = Boolean(requestConfig?.csrfTokenUnavailable)
      && isCsrfValidationFailure(error)
    if ((requestConfig?.csrfBootstrapFailed && !isRequestTimeout(error)) || tokenRejectedAfterBootstrapFailure) {
      if (!suppressErrorMessage) {
        ElMessage.error(i18n.global.t('messages.csrfBootstrapFailed'))
      }
      return Promise.reject(error)
    }

    if (error.response) {
      try {
        const connectionStore = useConnectionStore()
        connectionStore.markConnected()
      } catch (err) {
        console.debug('Connection store not available:', err)
      }
      // 服务器返回了错误状态码
      switch (status) {
        case 400:
          message = readErrorCode(error) === 'PLUGIN_PYTHON_DEPENDENCIES_PENDING'
            // A start that bypassed the dependency dialog (e.g. a batch start).
            ? i18n.global.t('pythonDependencies.startBlocked')
            : formatHttpError(error) || i18n.global.t('messages.badRequest')
          break
        case 401:
          message = i18n.global.t('auth.unauthorized')
          break
        case 403:
          message = formatHttpError(error) || i18n.global.t('auth.forbidden')
          break
        case 404: {
          message = formatHttpError(error) || i18n.global.t('messages.resourceNotFound')
          // 404 错误不显示通用错误消息，让调用方自己处理
          const preserveMessagesOn404 = Boolean(
            (error.config as ErrorDisplayRequestConfig | undefined)?.preserveMessagesOn404,
          )
          if (!preserveMessagesOn404) {
            ElMessage.closeAll()
          }
          break
        }
        case 500:
          message = formatHttpError(error) || i18n.global.t('messages.internalServerError')
          break
        case 503:
          message = formatHttpError(error) || i18n.global.t('messages.serviceUnavailable')
          break
        default: {
          if (readErrorCode(error) === 'PLUGIN_NOT_RUNNING') {
            const localized = i18n.global.t('plugins.hostedUi.pluginNotRunning')
            message = (localized && localized !== 'plugins.hostedUi.pluginNotRunning')
              ? localized
              : formatHttpError(error) || localized
          } else {
            message = formatHttpError(error) || i18n.global.t('messages.requestFailedWithStatus', { status })
          }
          break
        }
      }
      // Permission-store failures (e.g. on uninstall) get a message that says what to do.
      const permissionKey = permissionErrorKey(readErrorCode(error))
      if (permissionKey) {
        const sourceFile = permissionKey === 'pluginConsent.errors.corrupt'
          ? readPermissionErrorFile(error)
          : null
        if (sourceFile) {
          permissionMessageKey = 'pluginConsent.errors.corruptFile'
          permissionMessageParams = { file: sourceFile }
        } else {
          permissionMessageKey = permissionKey
        }
      }
    } else if (error.request && isRequestTimeout(error)) {
      // Axios 超时只说明当前请求未按时完成，不能据此标记服务器断连。
      const timeoutMessageKey = (error.config as ErrorDisplayRequestConfig | undefined)
        ?.timeoutErrorMessageKey || 'messages.requestTimeout'
      message = i18n.global.t(timeoutMessageKey)
    } else if (error.request) {
      // 只有独立健康检查也失败时，才将无响应请求归类为断网。
      const { serverHealthy, initiatedByThisRequest } = await probeServerHealth()
      message = serverHealthy
        ? i18n.global.t('messages.requestFailed')
        : i18n.global.t('messages.networkError')
      confirmedDisconnected = !serverHealthy
      let wasDisconnected = false
      try {
        const connectionStore = useConnectionStore()
        wasDisconnected = connectionStore.disconnected
        if (serverHealthy) {
          connectionStore.markConnected()
        } else if (initiatedByThisRequest) {
          connectionStore.markDisconnected()
        }
      } catch (err) {
        console.debug('Connection store not available:', err)
      }
      const now = Date.now()
      if (confirmedDisconnected && !suppressErrorMessage && !wasDisconnected
        && now - lastNetworkErrorShownAt > 15000) {
        lastNetworkErrorShownAt = now
        ElMessage.error(message)
      }
    } else {
      // 其他错误
      message = error.message || i18n.global.t('messages.requestFailed')
    }

    // 对于 401/403/404，不显示错误消息，交给调用方决定是否提示
    if (error.response && [401, 403, 404].includes(error.response.status)) {
      return Promise.reject(error)
    }
    
    if (confirmedDisconnected) {
      return Promise.reject(error)
    }

    if (!suppressErrorMessage) {
      // Waited for only here, where it is shown: its words load on demand.
      if (permissionMessageKey) {
        const readyKey = await messageKeyReady(permissionMessageKey)
        message = permissionMessageParams
          ? i18n.global.t(readyKey, permissionMessageParams)
          : i18n.global.t(readyKey)
      }
      ElMessage.error(message)
    }
    return Promise.reject(error)
  }
)

export default service
