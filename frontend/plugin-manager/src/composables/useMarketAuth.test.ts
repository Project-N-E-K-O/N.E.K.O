// @vitest-environment happy-dom

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ElMessage } from 'element-plus'
import { prepareExternalWindow } from '@/utils/openExternal'

import { useMarketAuth, type MarketAccountSummary } from './useMarketAuth'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    error: vi.fn(),
    info: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
}))

const popup = vi.hoisted(() => ({ blocked: false, open: vi.fn(), cancel: vi.fn() }))
vi.mock('@/utils/openExternal', () => ({ prepareExternalWindow: vi.fn(() => popup) }))

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise
  })
  return { promise, resolve }
}

const accountSummary: MarketAccountSummary = {
  authenticated: true,
  profile: { display_name: 'Old account' },
  sources: {
    auth: { status: 'ready' },
    market: { status: 'ready' },
  },
}

describe('useMarketAuth', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
    vi.unstubAllGlobals()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('starts one login across repeated clicks while fetching a token and polling', async () => {
    vi.useFakeTimers()
    const firstToken = deferred<Response>()
    const fetchMock = vi.fn()
      .mockReturnValueOnce(firstToken.promise)
      .mockResolvedValueOnce(jsonResponse({ auth_url: 'https://auth.test/authorize' }))
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    const firstClick = auth.startMarketLogin()
    const secondClick = auth.startMarketLogin()
    expect(prepareExternalWindow).toHaveBeenCalledOnce()
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(['/market/bridge-token'])
    expect(auth.marketAuthBusy.value).toBe(true)
    firstToken.resolve(jsonResponse({ bridge_token: 'bridge-token' }))
    await Promise.all([firstClick, secondClick])
    await auth.startMarketLogin()

    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(['/market/bridge-token', '/market/oauth/start'])
    expect(popup.open).toHaveBeenCalledExactlyOnceWith('https://auth.test/authorize')
    expect(auth.marketAuthBusy.value).toBe(true)
  })

  it('allows login after a missing token and retries a rejected bridge token once', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({}))
      .mockResolvedValueOnce(jsonResponse({ bridge_token: 'old-bridge-token' }))
      .mockResolvedValueOnce(jsonResponse({}, 403))
      .mockResolvedValueOnce(jsonResponse({ bridge_token: 'new-bridge-token' }))
      .mockResolvedValueOnce(jsonResponse({ auth_url: 'https://auth.test/authorize' }))
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    expect(auth.marketAuthBusy.value).toBe(false)
    expect(popup.cancel).toHaveBeenCalledOnce()
    expect(ElMessage.warning).toHaveBeenCalledWith('market.pairRequired')
    await auth.startMarketLogin()
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      '/market/bridge-token', '/market/bridge-token', '/market/oauth/start', '/market/bridge-token', '/market/oauth/start',
    ])
    expect(fetchMock.mock.calls[4]![1].headers.get('Authorization')).toBe('Bearer new-bridge-token')
    expect(prepareExternalWindow).toHaveBeenCalledTimes(2)
    expect(popup.open).toHaveBeenCalledOnce()
    expect(auth.marketAuthBusy.value).toBe(true)
  })

  it('reports a blocked authorization window without starting an OAuth session', async () => {
    vi.mocked(prepareExternalWindow).mockReturnValueOnce({ ...popup, blocked: true })
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()
    await auth.startMarketLogin()
    expect(fetchMock).not.toHaveBeenCalled()
    expect(auth.marketAuthBusy.value).toBe(false)
    expect(ElMessage.error).toHaveBeenCalledWith('knowledge.marketPopupBlocked')
  })

  it.each(['TimeoutError', 'AbortError'])('localizes a login request interrupted by %s', async name => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new DOMException('The operation timed out', name)))
    const auth = useMarketAuth()
    await auth.startMarketLogin()
    expect(ElMessage.error).toHaveBeenCalledWith('market.loginFailed')
    expect(popup.cancel).toHaveBeenCalledOnce()
    expect(auth.marketAuthBusy.value).toBe(false)
  })

  it('closes the reserved window and ignores a login response received after cancellation', async () => {
    const start = deferred<Response>()
    const fetchMock = vi.fn().mockResolvedValueOnce(jsonResponse({ bridge_token: 'bridge' }))
      .mockReturnValueOnce(start.promise)
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()
    const login = auth.startMarketLogin()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    auth.stopMarketAuthPolling()
    start.resolve(jsonResponse({ auth_url: 'https://auth.test/authorize' }))
    await login
    expect(popup.cancel).toHaveBeenCalledOnce()
    expect(popup.open).not.toHaveBeenCalled()
    expect(auth.marketAuthBusy.value).toBe(false)
  })

  it('keeps the OAuth lock when a readiness retry returns a guest session', async () => {
    vi.useFakeTimers()
    let starts = 0
    let checks = 0
    let completed = false
    vi.stubGlobal('fetch', async (path: string) => {
      if (path === '/market/bridge-token') return jsonResponse({ bridge_token: 'bridge' })
      if (path === '/market/oauth/start') { starts++; return jsonResponse({ auth_url: 'https://auth.test/authorize' }) }
      if (path === '/market/oauth/complete') return jsonResponse({ completed })
      if (path === '/market/oauth/status') return jsonResponse({ authenticated: false }, ++checks === 1 ? 503 : 200)
      throw new Error(path)
    })
    const auth = useMarketAuth()
    await auth.startMarketLogin()
    await auth.loadMarketAuthStatus()
    await vi.advanceTimersByTimeAsync(5000)
    expect(checks).toBe(2)
    expect(auth.marketAuthBusy.value).toBe(true)
    await auth.startMarketLogin()
    expect(starts).toBe(1)
    completed = true
    await vi.advanceTimersByTimeAsync(2000)
    expect(auth.marketAuthBusy.value).toBe(false)
  })

  it.each(['/market/bridge-token', '/market/oauth/status'])('recovers from a stalled %s status check', async stalled => {
    const controller = new AbortController()
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(controller.signal)
    let hang = true
    vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
      if (hang && path === stalled) {
        hang = false
        return new Promise<Response>((_, reject) => init?.signal?.addEventListener('abort', () => reject(new Error('timeout'))))
      }
      return jsonResponse(path === '/market/bridge-token' ? { bridge_token: 'bridge' } : { authenticated: true })
    })
    const auth = useMarketAuth()
    try {
      const pending = auth.loadMarketAuthStatus()
      await vi.waitFor(() => expect(hang).toBe(false))
      expect(timeout).toHaveBeenCalledWith(expect.any(Number))
      controller.abort()
      expect(await pending).toBe(false)
      expect(auth.marketAuthCheck.value).toBe('failed')
      timeout.mockReturnValue(new AbortController().signal)
      expect(await auth.loadMarketAuthStatus()).toBe(true)
      expect(auth.marketAuthCheck.value).toBe('ready')
    } finally { timeout.mockRestore() }
  })

  it.each(['/market/bridge-token', '/market/oauth/status'])('distinguishes a pairing rejection at %s from a service failure', async denied => {
    vi.stubGlobal('fetch', async (path: string) => path === denied
      ? jsonResponse({}, 403) : jsonResponse({ bridge_token: 'bridge' }))
    const auth = useMarketAuth()
    expect(await auth.loadMarketAuthStatus()).toBe(false)
    expect(auth.marketAuthCheck.value).toBe('unpaired')
  })

  it('keeps Auth connected and warns when Market is temporarily unavailable', async () => {
    vi.useFakeTimers()
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete') {
        return jsonResponse({
          completed: true,
          authenticated: true,
          market_state: 'unavailable',
          retryable: true,
        })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        return jsonResponse({
          authenticated: true,
          market_state: statusCalls === 1 ? 'unavailable' : 'ready',
          retryable: statusCalls === 1,
          user: statusCalls === 1 ? null : { username: 'recovered-user' },
        })
      }
      if (path === '/market/oauth/account-summary') {
        return jsonResponse({
          authenticated: true,
          sources: {
            auth: { status: 'ready' },
            market: { status: 'unavailable' },
          },
        })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    await vi.advanceTimersByTimeAsync(2000)

    expect(auth.marketAuth.value.authenticated).toBe(true)
    expect(auth.marketAuth.value.market_state).toBe('unavailable')
    expect(auth.marketAuthStateMessageKey.value).toBe('market.marketUnavailable')
    expect(ElMessage.warning).toHaveBeenCalledWith('market.marketUnavailable')
    expect(ElMessage.success).not.toHaveBeenCalled()
    expect(auth.marketAuthBusy.value).toBe(false)

    await vi.advanceTimersByTimeAsync(5000)

    expect(statusCalls).toBe(2)
    expect(auth.marketAuth.value.market_state).toBe('ready')
    expect(ElMessage.success).toHaveBeenCalledWith('market.loginSuccess')
  })

  it('stops readiness retries after bounded exponential backoff', async () => {
    vi.useFakeTimers()
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        return jsonResponse({
          authenticated: false,
          auth_state: 'pending',
          retryable: true,
        })
      }
      if (path === '/market/oauth/logout') {
        return jsonResponse({ message: 'ok' })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    expect(await auth.loadMarketAuthStatus()).toBe(true)
    await vi.advanceTimersByTimeAsync(195000)

    expect(statusCalls).toBe(7)
    expect(vi.getTimerCount()).toBe(0)
    expect(auth.marketAuthBusy.value).toBe(false)
    expect(auth.marketAuth.value.auth_state).toBe('pending')

    await auth.logoutMarketAccount()

    expect(fetchMock).toHaveBeenCalledWith('/market/oauth/logout', expect.any(Object))
    expect(auth.marketAuth.value.authenticated).toBe(false)
  })

  it('clears pending state when a retry cannot refresh the bridge token', async () => {
    vi.useFakeTimers()
    let bridgeTokenCalls = 0
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        bridgeTokenCalls += 1
        return jsonResponse({
          bridge_token: bridgeTokenCalls === 1 ? 'fresh-bridge-token' : '',
        })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        return jsonResponse({
          authenticated: false,
          auth_state: 'pending',
          retryable: true,
        })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    expect(await auth.loadMarketAuthStatus()).toBe(true)
    await vi.advanceTimersByTimeAsync(5000)

    expect(statusCalls).toBe(1)
    expect(vi.getTimerCount()).toBe(0)
    expect(auth.marketAuthBusy.value).toBe(false)
    expect(auth.marketAuth.value.auth_state).toBeUndefined()
  })

  it('clears pending state when a retry receives a terminal status error', async () => {
    vi.useFakeTimers()
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        if (statusCalls > 1) {
          return jsonResponse({ detail: 'not authorized' }, 401)
        }
        return jsonResponse({
          authenticated: false,
          auth_state: 'pending',
          retryable: true,
        })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    expect(await auth.loadMarketAuthStatus()).toBe(true)
    await vi.advanceTimersByTimeAsync(5000)

    expect(statusCalls).toBe(2)
    expect(vi.getTimerCount()).toBe(0)
    expect(auth.marketAuthBusy.value).toBe(false)
    expect(auth.marketAuth.value.auth_state).toBeUndefined()
  })

  it('falls back to a localized error for an unknown Market state', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete' || path === '/market/oauth/status') {
        return jsonResponse({
          completed: true,
          authenticated: true,
          auth_state: 'ready',
          market_state: 'future_state',
          retryable: false,
        })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    await vi.advanceTimersByTimeAsync(2000)

    expect(auth.marketAuthStateMessageKey.value).toBe('market.loginFailed')
    expect(ElMessage.warning).toHaveBeenCalledWith('market.loginFailed')
  })

  it('keeps the token pending until Auth confirms the subject', async () => {
    vi.useFakeTimers()
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete') {
        return jsonResponse({
          completed: true,
          authenticated: false,
          auth_state: 'pending',
          market_state: null,
          retryable: true,
        })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        return jsonResponse(
          statusCalls === 1
            ? {
                authenticated: false,
                auth_state: 'pending',
                market_state: null,
                retryable: true,
              }
            : {
                authenticated: true,
                auth_state: 'ready',
                market_state: 'ready',
                retryable: false,
                user: { username: 'confirmed-user' },
              }
        )
      }
      if (path === '/market/oauth/account-summary') {
        return jsonResponse(accountSummary)
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    await vi.advanceTimersByTimeAsync(2000)

    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(auth.marketAuth.value.auth_state).toBe('pending')
    expect(auth.marketAuthStateMessageKey.value).toBe('market.authVerificationPending')
    expect(ElMessage.warning).toHaveBeenCalledWith('market.authVerificationPending')
    expect(ElMessage.success).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(5000)

    expect(statusCalls).toBe(2)
    expect(auth.marketAuth.value.authenticated).toBe(true)
    expect(auth.marketAuth.value.auth_state).toBe('ready')
    expect(auth.marketAuth.value.market_state).toBe('ready')
    expect(ElMessage.success).toHaveBeenCalledWith('market.loginSuccess')
  })

  it('continues retrying a persisted pending identity after a status network error', async () => {
    vi.useFakeTimers()
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        if (statusCalls === 1) {
          throw new Error('temporary status network failure')
        }
        return jsonResponse({
          authenticated: true,
          auth_state: 'ready',
          market_state: 'ready',
          retryable: false,
          user: { username: 'recovered-user' },
        })
      }
      if (path === '/market/oauth/account-summary') {
        return jsonResponse(accountSummary)
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    expect(await auth.loadMarketAuthStatus()).toBe(false)
    await vi.advanceTimersByTimeAsync(5000)

    expect(statusCalls).toBe(2)
    expect(auth.marketAuth.value.authenticated).toBe(true)
    expect(auth.marketAuth.value.auth_state).toBe('ready')
    expect(auth.marketAuth.value.market_state).toBe('ready')
    expect(ElMessage.success).not.toHaveBeenCalled()
  })

  it('keeps readiness retries active when logout returns an HTTP error', async () => {
    vi.useFakeTimers()
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        return jsonResponse({
          authenticated: true,
          auth_state: 'ready',
          market_state: 'unavailable',
          retryable: true,
        })
      }
      if (path === '/market/oauth/logout') {
        return jsonResponse({ detail: 'logout rejected' }, 500)
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    expect(await auth.loadMarketAuthStatus()).toBe(true)

    await expect(auth.logoutMarketAccount()).rejects.toThrow('logout rejected')
    await vi.advanceTimersByTimeAsync(5000)

    expect(auth.marketAuth.value.authenticated).toBe(true)
    expect(statusCalls).toBe(2)
    expect(ElMessage.success).not.toHaveBeenCalled()
    expect(auth.marketAuthBusy.value).toBe(false)
  })

  it('does not restore Market readiness after logout during an in-flight retry', async () => {
    vi.useFakeTimers()
    const retryStatus = deferred<Response>()
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete') {
        return jsonResponse({
          completed: true,
          authenticated: true,
          market_state: 'unavailable',
          retryable: true,
        })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        if (statusCalls === 1) {
          return jsonResponse({
            authenticated: true,
            market_state: 'unavailable',
            retryable: true,
          })
        }
        return retryStatus.promise
      }
      if (path === '/market/oauth/logout') {
        return jsonResponse({ message: 'ok' })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    await vi.advanceTimersByTimeAsync(2000)
    await vi.advanceTimersByTimeAsync(5000)
    expect(statusCalls).toBe(2)

    await auth.logoutMarketAccount()
    retryStatus.resolve(jsonResponse({
      authenticated: true,
      market_state: 'ready',
      user: { username: 'late-user' },
    }))
    await vi.advanceTimersByTimeAsync(0)

    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(ElMessage.success).toHaveBeenCalledTimes(1)
    expect(ElMessage.success).toHaveBeenCalledWith('market.logoutSuccess')
  })

  it('does not apply an OAuth completion that returns after logout', async () => {
    vi.useFakeTimers()
    const pendingComplete = deferred<Response>()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete') {
        return pendingComplete.promise
      }
      if (path === '/market/oauth/logout') {
        return jsonResponse({ message: 'ok' })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    const completing = vi.advanceTimersByTimeAsync(2000)
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/market/oauth/complete', expect.any(Object))
    })

    await auth.logoutMarketAccount()
    pendingComplete.resolve(jsonResponse({
      completed: true,
      authenticated: true,
      auth_state: 'ready',
      market_state: 'ready',
    }))
    await completing

    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(ElMessage.success).toHaveBeenCalledTimes(1)
    expect(ElMessage.success).toHaveBeenCalledWith('market.logoutSuccess')
  })

  it('does not show an OAuth completion error that returns after logout', async () => {
    vi.useFakeTimers()
    const pendingComplete = deferred<Response>()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete') {
        return pendingComplete.promise
      }
      if (path === '/market/oauth/logout') {
        return jsonResponse({ message: 'ok' })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    const completing = vi.advanceTimersByTimeAsync(2000)
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/market/oauth/complete', expect.any(Object))
    })

    await auth.logoutMarketAccount()
    pendingComplete.resolve(jsonResponse({ detail: 'late OAuth failure' }, 502))
    await completing

    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(ElMessage.error).not.toHaveBeenCalled()
    expect(ElMessage.success).toHaveBeenCalledTimes(1)
    expect(ElMessage.success).toHaveBeenCalledWith('market.logoutSuccess')
  })

  it('does not show a late login success after logout during summary loading', async () => {
    vi.useFakeTimers()
    const pendingSummary = deferred<Response>()
    let statusCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete') {
        return jsonResponse({
          completed: true,
          authenticated: true,
          auth_state: 'ready',
          market_state: 'unavailable',
          retryable: true,
        })
      }
      if (path === '/market/oauth/status') {
        statusCalls += 1
        return jsonResponse({
          authenticated: true,
          auth_state: 'ready',
          market_state: statusCalls === 1 ? 'unavailable' : 'ready',
          retryable: statusCalls === 1,
        })
      }
      if (path === '/market/oauth/account-summary') {
        return pendingSummary.promise
      }
      if (path === '/market/oauth/logout') {
        return jsonResponse({ message: 'ok' })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    await vi.advanceTimersByTimeAsync(2000)
    const retry = vi.advanceTimersByTimeAsync(5000)
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/market/oauth/account-summary', expect.any(Object))
    })

    await auth.logoutMarketAccount()
    pendingSummary.resolve(jsonResponse(accountSummary))
    await retry

    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(ElMessage.success).toHaveBeenCalledTimes(1)
    expect(ElMessage.success).toHaveBeenCalledWith('market.logoutSuccess')
  })

  it('does not show a late login success after logout during immediate status loading', async () => {
    vi.useFakeTimers()
    const pendingStatus = deferred<Response>()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete') {
        return jsonResponse({
          completed: true,
          authenticated: true,
          auth_state: 'ready',
          market_state: 'ready',
          retryable: false,
        })
      }
      if (path === '/market/oauth/status') {
        return pendingStatus.promise
      }
      if (path === '/market/oauth/logout') {
        return jsonResponse({ message: 'ok' })
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    const completing = vi.advanceTimersByTimeAsync(2000)
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/market/oauth/status', expect.any(Object))
    })

    await auth.logoutMarketAccount()
    pendingStatus.resolve(jsonResponse({
      authenticated: true,
      auth_state: 'ready',
      market_state: 'ready',
    }))
    await completing

    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(ElMessage.success).toHaveBeenCalledTimes(1)
    expect(ElMessage.success).toHaveBeenCalledWith('market.logoutSuccess')
  })

  it('localizes an Auth token rejection from OAuth completion', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      if (path === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-bridge-token' })
      }
      if (path === '/market/oauth/start') {
        return jsonResponse({ auth_url: 'https://auth.test/authorize' })
      }
      if (path === '/market/oauth/complete') {
        return jsonResponse({ detail: 'auth_token_rejected' }, 401)
      }
      throw new Error(`Unexpected request: ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()

    await auth.startMarketLogin()
    await vi.advanceTimersByTimeAsync(2000)

    expect(ElMessage.error).toHaveBeenCalledWith('market.authTokenRejected')
    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(auth.marketAuthBusy.value).toBe(false)
  })

  it('reconciles an explicitly expired account summary with the auth state', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input) === '/market/bridge-token') {
          return jsonResponse({ bridge_token: 'bridge-token' })
        }
        return jsonResponse({
          authenticated: false,
          sources: {
            auth: { status: 'unavailable' },
            market: { status: 'unavailable' },
          },
        })
      })
    )
    const auth = useMarketAuth()
    auth.marketAuth.value = { authenticated: true }

    await auth.loadMarketAccountSummary()

    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(auth.marketAccountSummary.value).toBeNull()
    expect(auth.marketAccountSummaryBusy.value).toBe(false)
  })

  it('does not restore an old account summary after logout', async () => {
    const pendingSummary = deferred<Response>()
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      if (String(input) === '/market/bridge-token') {
        return Promise.resolve(jsonResponse({ bridge_token: 'bridge-token' }))
      }
      if (String(input).endsWith('/account-summary')) return pendingSummary.promise
      if (String(input).endsWith('/logout')) return Promise.resolve(jsonResponse({ message: 'ok' }))
      return Promise.reject(new Error(`Unexpected request: ${String(input)}`))
    })
    vi.stubGlobal('fetch', fetchMock)
    const auth = useMarketAuth()
    auth.marketAuth.value = { authenticated: true }

    const loading = auth.loadMarketAccountSummary()
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/market/oauth/account-summary', expect.any(Object))
    })

    await auth.logoutMarketAccount()
    pendingSummary.resolve(jsonResponse(accountSummary))
    await loading

    expect(auth.marketAuth.value.authenticated).toBe(false)
    expect(auth.marketAccountSummary.value).toBeNull()
    expect(auth.marketAccountSummaryBusy.value).toBe(false)
  })

  it('purges legacy persisted neko_bridge_token without reading it into memory', async () => {
    const sentAuthHeaders: Array<string | null> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/market/bridge-token') {
        return jsonResponse({ bridge_token: 'fresh-memory-token' })
      }
      const headers = new Headers(init?.headers)
      sentAuthHeaders.push(headers.get('Authorization'))
      return jsonResponse({ authenticated: true, user: { username: 'neko' } })
    })
    vi.stubGlobal('fetch', fetchMock)

    localStorage.setItem('neko_bridge_token', 'legacy-persisted-token')
    const auth = useMarketAuth()
    expect(localStorage.getItem('neko_bridge_token')).toBeNull()

    // Also verify storage cleanup runs safely on token refresh when removeItem throws.
    localStorage.setItem('neko_bridge_token', 'legacy-reseeded')
    await auth.loadMarketAuthStatus()
    expect(localStorage.getItem('neko_bridge_token')).toBeNull()
    expect(sentAuthHeaders).toEqual(['Bearer fresh-memory-token'])

    const removeSpy = vi.spyOn(localStorage, 'removeItem').mockImplementation(() => {
      throw new DOMException('Blocked', 'SecurityError')
    })
    try {
      const authWithBlockedStorage = useMarketAuth()
      await authWithBlockedStorage.loadMarketAuthStatus()
      expect(authWithBlockedStorage.marketAuth.value.authenticated).toBe(true)
    } finally {
      removeSpy.mockRestore()
    }
  })
})
