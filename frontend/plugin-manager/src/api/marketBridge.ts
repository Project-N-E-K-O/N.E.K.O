/**
 * Same-origin, token-authenticated access to the local Market bridge.
 *
 * The bridge lives on the plugin server that also serves this SPA, so every
 * call goes to a relative ``/market/*`` path. The token is fetched once from
 * ``/market/bridge-token`` and re-fetched once on a 403 before giving up.
 *
 * Extracted from three near-identical copies (MarketPanel, the update store,
 * and now the install-task store) — keep this the only implementation.
 */
const LOG_PREFIX = '[market-bridge]'
const LEGACY_TOKEN_STORAGE_KEY = 'neko_bridge_token'
export const MARKET_AUTH_CHANGED_EVENT = 'neko-market-auth-changed'

let cachedToken = ''
let inflightToken: Promise<string> | null = null

/** Best-effort cleanup of the retired persistent bridge token key. */
export function clearLegacyBridgeTokenStorage(): void {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.removeItem(LEGACY_TOKEN_STORAGE_KEY)
    }
  } catch {
    // Restricted or disabled storage contexts can ignore cleanup failures.
  }
}

export async function ensureBridgeToken(forceRefresh = false): Promise<string> {
  clearLegacyBridgeTokenStorage()
  if (forceRefresh) {
    cachedToken = ''
  }
  if (cachedToken) return cachedToken
  if (inflightToken) return inflightToken

  inflightToken = (async () => {
    try {
      const res = await fetch('/market/bridge-token')
      if (res.ok) {
        const data = await res.json().catch(() => null)
        const token = String(data?.bridge_token || '')
        if (token) {
          cachedToken = token
        }
      }
    } catch (err) {
      console.warn(LOG_PREFIX, 'token request failed', err)
    }
    return cachedToken
  })()

  try {
    return await inflightToken
  } finally {
    inflightToken = null
  }
}

/**
 * Returns ``null`` when the bridge is unreachable or unauthenticated, so
 * callers treat transport failure as a value instead of an exception.
 *
 * ``throwOnTransportError`` rethrows a rejected ``fetch`` instead: install
 * callers read ``null`` as "pairing required", and must not report a transient
 * local network failure as an authentication problem.
 */
export async function fetchBridge(
  path: string,
  init?: RequestInit,
  options: {
    retryOnForbidden?: boolean
    throwOnTransportError?: boolean
    authorizationHeader?: boolean
  } = {},
): Promise<Response | null> {
  const token = await ensureBridgeToken()
  if (!token) {
    console.warn(LOG_PREFIX, 'request skipped: no bridge token', path)
    return null
  }

  function send(bridgeToken: string): Promise<Response> {
    // Always transmit the bridge token via Authorization header (never URL query params).
    const headers = new Headers(init?.headers)
    headers.set('Authorization', `Bearer ${bridgeToken}`)
    return fetch(path, { ...init, headers })
  }

  let res: Response
  try {
    res = await send(token)
  } catch (err) {
    console.warn(LOG_PREFIX, 'request failed', path, err)
    if (options.throwOnTransportError) throw err
    return null
  }
  if (res.status !== 403 || options.retryOnForbidden === false) return res

  const freshToken = await ensureBridgeToken(true)
  if (!freshToken) return res
  try {
    return await send(freshToken)
  } catch (err) {
    console.warn(LOG_PREFIX, 'retry failed', path, err)
    if (options.throwOnTransportError) throw err
    return null
  }
}

/** Stable error code out of a bridge error body (``detail.code`` or ``code``). */
export function readErrorCode(body: unknown): string {
  const record = (body && typeof body === 'object' ? body : {}) as Record<string, unknown>
  const detail = record.detail && typeof record.detail === 'object'
    ? record.detail as Record<string, unknown>
    : null
  return String(detail?.code || detail?.error_code || record.code || record.error_code || '')
}
