import { computed, onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { openExternalUrl } from '@/utils/openExternal'
import { MARKET_AUTH_CHANGED_EVENT } from '@/api/marketBridge'

type MarketOAuthState =
  | 'ready'
  | 'token_rejected'
  | 'forbidden'
  | 'identity_conflict'
  | 'unavailable'
  | 'invalid_response'
type AuthOAuthState = 'ready' | 'pending'

const marketAuthStateMessageKeys: Record<Exclude<MarketOAuthState, 'ready'>, string> = {
  token_rejected: 'market.marketTokenRejected',
  forbidden: 'market.marketForbidden',
  identity_conflict: 'market.marketIdentityConflict',
  unavailable: 'market.marketUnavailable',
  invalid_response: 'market.marketInvalidResponse',
}

const MARKET_READINESS_MAX_RETRIES = 6
const MARKET_READINESS_BASE_DELAY_MS = 5000
const MARKET_READINESS_MAX_DELAY_MS = 60000

function marketAuthMessageKey(state: unknown): string {
  if (
    typeof state === 'string'
    && Object.prototype.hasOwnProperty.call(marketAuthStateMessageKeys, state)
  ) {
    return marketAuthStateMessageKeys[state as keyof typeof marketAuthStateMessageKeys]
  }
  return 'market.loginFailed'
}

interface MarketAuthStatus {
  authenticated: boolean
  auth_state?: AuthOAuthState | null
  market_state?: MarketOAuthState | null
  retryable?: boolean
  user?: {
    username?: string
    display_name?: string
    email?: string
  } | null
  expires_at?: number | null
  market_web_url?: string
}

export interface MarketAccountSummary {
  authenticated: boolean
  profile?: {
    display_name?: string | null
    username?: string | null
    avatar_url?: string | null
    login_method?: string | null
  } | null
  market?: {
    member_days?: number | null
    published_plugins?: number | null
    installed_plugins?: number | null
    total_downloads?: number | null
  } | null
  sources: Record<string, { status: 'ready' | 'unavailable' }>
  expires_at?: number | null
}

export function useMarketAuth() {
  const { t } = useI18n()
  const marketAuth = ref<MarketAuthStatus>({ authenticated: false })
  const marketAuthCheck = ref<'idle' | 'loading' | 'ready' | 'failed'>('idle')
  const marketAccountSummary = ref<MarketAccountSummary | null>(null)
  const marketAccountSummaryBusy = ref(false)
  const marketAuthBusy = ref(false)
  const marketLogoutBusy = ref(false)
  const bridgeToken = ref(localStorage.getItem('neko_bridge_token') || '')
  let marketAuthPollTimer: number | null = null
  let marketReadinessRetryTimer: number | null = null
  let marketReadinessRetryAttempts = 0
  let marketReadinessUserInitiated = false
  let marketAuthStatusGeneration = 0
  let accountSummaryGeneration = 0
  // Sticky stop flag for the recursive setTimeout poll loop. Read by
  // ``tick`` and ``schedule`` inside ``startMarketAuthPolling`` so a
  // pending timer that fires after ``stopMarketAuthPolling`` exits early.
  let pollingStopped = false

  const marketAuthDisplayName = computed(() => {
    const user = marketAuth.value.user
    return user?.display_name || user?.username || user?.email || t('market.account')
  })
  const marketAuthStateMessageKey = computed(() => {
    if (marketAuth.value.auth_state === 'pending') {
      return 'market.authVerificationPending'
    }
    const state = marketAuth.value.market_state
    return state && state !== 'ready' ? marketAuthMessageKey(state) : ''
  })

  async function ensureBridgeToken(options: { forceRefresh?: boolean } = {}): Promise<string> {
    if (bridgeToken.value && !options.forceRefresh) return bridgeToken.value
    if (options.forceRefresh) {
      bridgeToken.value = ''
      localStorage.removeItem('neko_bridge_token')
    }
    try {
      const res = await fetch('/market/bridge-token')
      if (res.ok) {
        const data = await res.json()
        if (data.bridge_token) {
          bridgeToken.value = data.bridge_token
          localStorage.setItem('neko_bridge_token', data.bridge_token)
        }
      }
    } catch {
      // 登录是增强能力，失败时让调用方按未配对处理。
    }
    if (!bridgeToken.value && !options.forceRefresh) {
      bridgeToken.value = localStorage.getItem('neko_bridge_token') || ''
    }
    return bridgeToken.value
  }

  /**
   * Wrap ``fetch`` with the bridge ``Authorization: Bearer`` header.
   *
   * Phase 3 of the PR-1480 review-fix work (bug 1.6 / req 2.6): all
   * ``/market/oauth/*`` calls used to attach the bridge token via
   * ``?token=...`` query string, which leaks the token into:
   *   - browser history,
   *   - ``Referer`` headers when the page navigates,
   *   - reverse-proxy / CDN access logs.
   *
   * The backend (see ``plugin/server/routes/market_bridge.py::_verify_token``)
   * accepts BOTH the legacy ``?token=...`` query parameter and the
   * preferred ``Authorization: Bearer <token>`` header, with the header
   * winning when both are present. This helper enforces "header always,
   * never query" on the frontend side.
   *
   * Scope is intentionally narrow — only ``/market/oauth/*`` is migrated.
   * ``/market/install``, ``/market/tasks/*``, ``/market/installed``,
   * ``/market/token-exchange``, and ``/market/bridge-token`` are NOT
   * migrated in this PR (see design.md § Out of Scope) because they are
   * not the leakage vector and changing them would expand the cross-
   * process blast radius without proportional benefit.
   *
   * If ``ensureBridgeToken`` returns an empty string the helper still
   * issues the request without the header — callers handle the resulting
   * 403 the same way they handled the legacy "no token" case (typically
   * by surfacing ``market.pairRequired``).
   */
  async function authedFetch(input: string, init: RequestInit = {}): Promise<Response> {
    const token = await ensureBridgeToken()
    const headers = new Headers(init.headers)
    if (token) headers.set('Authorization', `Bearer ${token}`)
    return fetch(input, { ...init, headers })
  }

  async function loadMarketAuthStatus(
    options: { userInitiated?: boolean } = {}
  ): Promise<boolean> {
    const generation = ++marketAuthStatusGeneration
    marketAuthCheck.value = 'loading'
    try {
      const token = await ensureBridgeToken({ forceRefresh: true })
      if (!token || generation !== marketAuthStatusGeneration) {
        if (generation === marketAuthStatusGeneration) {
          finishMarketReadinessRetry(options.userInitiated)
        }
        return false
      }
      const res = await authedFetch('/market/oauth/status')
      if (!res.ok || generation !== marketAuthStatusGeneration) {
        if (res.status >= 500 && generation === marketAuthStatusGeneration) {
          scheduleMarketReadinessRetry(options.userInitiated)
        } else if (generation === marketAuthStatusGeneration) {
          finishMarketReadinessRetry(options.userInitiated)
        }
        return false
      }
      const status = await res.json()
      if (generation !== marketAuthStatusGeneration) return false
      marketAuth.value = status
      marketAuthCheck.value = 'ready'
      if (status.retryable) {
        scheduleMarketReadinessRetry(options.userInitiated)
      } else {
        resetMarketReadinessRetryState()
      }
      return true
    } catch {
      // 登录态只是增强能力，失败不影响 Market 浏览和安装。
      if (generation === marketAuthStatusGeneration) {
        scheduleMarketReadinessRetry(options.userInitiated)
      }
      return false
    } finally {
      if (generation === marketAuthStatusGeneration && marketAuthCheck.value === 'loading') {
        marketAuthCheck.value = 'failed'
      }
    }
  }

  async function loadMarketAccountSummary(): Promise<void> {
    const generation = ++accountSummaryGeneration
    if (!marketAuth.value.authenticated) {
      marketAccountSummary.value = null
      marketAccountSummaryBusy.value = false
      return
    }
    const token = await ensureBridgeToken()
    if (generation !== accountSummaryGeneration || !marketAuth.value.authenticated) return
    if (!token) {
      marketAccountSummaryBusy.value = false
      return
    }
    marketAccountSummaryBusy.value = true
    try {
      const res = await authedFetch('/market/oauth/account-summary')
      if (!res.ok) return
      const summary = await res.json() as MarketAccountSummary
      if (generation !== accountSummaryGeneration || !marketAuth.value.authenticated) return
      if (!summary.authenticated) {
        marketAuth.value = { authenticated: false }
        marketAccountSummary.value = null
        return
      }
      marketAccountSummary.value = summary
    } catch {
      // The small account card is progressive enhancement. Keep the known
      // login status when one source is temporarily unavailable.
    } finally {
      if (generation === accountSummaryGeneration) {
        marketAccountSummaryBusy.value = false
      }
    }
  }

  function notifyMarketAuthState(status: MarketAuthStatus): void {
    if (status.auth_state === 'pending') {
      ElMessage.warning(t('market.authVerificationPending'))
      return
    }
    const state = status.market_state
    if (!state || state === 'ready') {
      ElMessage.success(t('market.loginSuccess'))
      return
    }
    ElMessage.warning(t(marketAuthMessageKey(state)))
  }

  function invalidateAccountSummaryRequests(): void {
    accountSummaryGeneration += 1
    marketAccountSummaryBusy.value = false
  }

  function stopMarketAuthPolling(): void {
    pollingStopped = true
    if (marketAuthPollTimer !== null) {
      clearTimeout(marketAuthPollTimer)
      marketAuthPollTimer = null
    }
  }

  function clearMarketReadinessRetryTimer(): void {
    if (marketReadinessRetryTimer !== null) {
      clearTimeout(marketReadinessRetryTimer)
      marketReadinessRetryTimer = null
    }
  }

  function resetMarketReadinessRetryState(): void {
    clearMarketReadinessRetryTimer()
    marketReadinessRetryAttempts = 0
    marketReadinessUserInitiated = false
  }

  function stopMarketReadinessRetry(): void {
    marketAuthStatusGeneration += 1
    if (marketAuthCheck.value === 'loading') marketAuthCheck.value = 'idle'
    resetMarketReadinessRetryState()
  }

  function finishMarketReadinessRetry(
    userInitiated = false,
    preservePending = false
  ): void {
    const authWasPending = marketAuth.value.auth_state === 'pending'
    const shouldNotify = (
      authWasPending
      && (marketReadinessUserInitiated || userInitiated)
    )
    resetMarketReadinessRetryState()
    marketAuthBusy.value = false
    if (authWasPending && !preservePending) {
      marketAuth.value = {
        authenticated: false,
        market_web_url: marketAuth.value.market_web_url,
      }
    }
    if (shouldNotify) {
      ElMessage.warning(t('market.loginPending'))
    }
  }

  function scheduleMarketReadinessRetry(userInitiated = false): void {
    clearMarketReadinessRetryTimer()
    marketReadinessUserInitiated ||= userInitiated
    if (marketReadinessRetryAttempts >= MARKET_READINESS_MAX_RETRIES) {
      finishMarketReadinessRetry(false, true)
      return
    }
    const attempt = marketReadinessRetryAttempts++
    const delay = Math.min(
      MARKET_READINESS_BASE_DELAY_MS * 2 ** attempt,
      MARKET_READINESS_MAX_DELAY_MS
    )
    marketReadinessRetryTimer = window.setTimeout(async () => {
      marketReadinessRetryTimer = null
      const retryWasUserInitiated = marketReadinessUserInitiated
      const applied = await loadMarketAuthStatus({
        userInitiated: retryWasUserInitiated,
      })
      if (!applied) return
      if (marketAuth.value.auth_state === 'pending') {
        marketAuthBusy.value = marketReadinessRetryAttempts > 0
        return
      }
      marketAuthBusy.value = false
      if (!marketAuth.value.authenticated) return
      if (marketAuth.value.market_state === 'ready') {
        window.dispatchEvent(new Event(MARKET_AUTH_CHANGED_EVENT))
        const appliedGeneration = marketAuthStatusGeneration
        await loadMarketAccountSummary()
        if (
          appliedGeneration !== marketAuthStatusGeneration
          || !marketAuth.value.authenticated
        ) return
        if (retryWasUserInitiated) {
          ElMessage.success(t('market.loginSuccess'))
        }
        return
      }
    }, delay)
  }

  /**
   * Poll ``/market/oauth/complete`` until the user finishes the OAuth flow.
   *
   * Implementation notes:
   *
   * - **Recursive setTimeout instead of setInterval**: ``setInterval`` fires
   *   every 2s independent of how long the previous request took; if the
   *   network round-trip exceeds 2s the next interval starts a *parallel*
   *   request, and both ``then`` branches race to call
   *   ``stopMarketAuthPolling`` / ``ElMessage.success`` / ``loginFailed``.
   *   With recursive setTimeout we only schedule the next tick after the
   *   previous one finishes (or is skipped because ``inFlight``).
   * - ``inFlight`` belt-and-suspenders: if a tick is somehow scheduled
   *   while the previous fetch is still in flight (race with manual
   *   ``startMarketAuthPolling`` re-entry), the new tick exits early and
   *   schedules the next one.
   * - ``pollingStopped`` is module-private (set by
   *   ``stopMarketAuthPolling``) and re-checked inside ``tick`` so that a
   *   scheduled tick still pending when the user navigates away exits
   *   without firing any UI side effect.
   * - The ``finally`` block resets ``inFlight`` even on thrown errors so
   *   the very next ``stopMarketAuthPolling`` (called inside the catch
   *   branch) doesn't leave the flag pinned to ``true`` and block any
   *   future ``startMarketAuthPolling`` call from polling.
   */
  function startMarketAuthPolling(): void {
    stopMarketAuthPolling()
    pollingStopped = false
    let inFlight = false
    const deadline = Date.now() + 5 * 60 * 1000

    const tick = async () => {
      if (pollingStopped) return
      if (Date.now() > deadline) {
        stopMarketAuthPolling()
        marketAuthBusy.value = false
        ElMessage.warning(t('market.loginPending'))
        return
      }
      if (inFlight) {
        // Defensive: should never happen with recursive setTimeout, but
        // keeps the contract explicit for future maintainers.
        schedule()
        return
      }

      const token = await ensureBridgeToken()
      if (pollingStopped) return
      if (!token) {
        schedule()
        return
      }

      inFlight = true
      try {
        const res = await authedFetch('/market/oauth/complete', {
          method: 'POST',
        })
        if (!res.ok) {
          const err = await res.json().catch(() => ({}))
          throw new Error(
            err.detail === 'auth_token_rejected'
              ? t('market.authTokenRejected')
              : err.detail || t('market.loginFailed')
          )
        }
        const data = await res.json()
        if (pollingStopped) return
        if (data.completed) {
          stopMarketAuthPolling()
          marketAuthBusy.value = false
          marketAuth.value = data
          const statusApplied = await loadMarketAuthStatus({ userInitiated: true })
          if (!statusApplied) return
          if (marketAuth.value.auth_state === 'pending') {
            marketAuthBusy.value = true
          } else if (marketAuth.value.market_state === 'ready') {
            window.dispatchEvent(new Event(MARKET_AUTH_CHANGED_EVENT))
            const appliedGeneration = marketAuthStatusGeneration
            await loadMarketAccountSummary()
            if (
              appliedGeneration !== marketAuthStatusGeneration
              || !marketAuth.value.authenticated
            ) return
          }
          notifyMarketAuthState(marketAuth.value)
          return
        }
      } catch (error) {
        if (pollingStopped) return
        stopMarketAuthPolling()
        marketAuthBusy.value = false
        ElMessage.error(error instanceof Error ? error.message : t('market.loginFailed'))
        return
      } finally {
        // Reset BEFORE schedule() so a re-entrant
        // ``startMarketAuthPolling`` call (e.g. user clicks "log in" again
        // after an error) doesn't see a stale ``true``.
        inFlight = false
      }

      schedule()
    }

    const schedule = () => {
      if (pollingStopped) return
      marketAuthPollTimer = window.setTimeout(tick, 2000)
    }

    schedule()
  }

  async function startMarketLogin(retried = false): Promise<void> {
    if (!retried && marketAuthBusy.value) return
    marketAuthBusy.value = true
    stopMarketReadinessRetry()
    try {
      const token = await ensureBridgeToken({ forceRefresh: true })
      if (!token) {
        marketAuthBusy.value = false
        ElMessage.warning(t('market.pairRequired'))
        return
      }
      const res = await authedFetch('/market/oauth/start', {
        method: 'POST',
      })
      if (res.status === 403) {
        bridgeToken.value = ''
        localStorage.removeItem('neko_bridge_token')
        if (!retried) return startMarketLogin(true)
        throw new Error(t('market.pairRequired'))
      }
      if (!res.ok) {
        const err = await res.json().catch(() => ({}))
        throw new Error(err.detail || t('market.loginFailed'))
      }
      const data = await res.json()
      if (data.auth_url) {
        openExternalUrl(data.auth_url)
        ElMessage.info(t('market.loginStarted'))
        startMarketAuthPolling()
      } else {
        throw new Error(t('market.loginFailed'))
      }
    } catch (error) {
      marketAuthBusy.value = false
      ElMessage.error(error instanceof Error ? error.message : t('market.loginFailed'))
    }
  }

  async function logoutMarketAccount(): Promise<void> {
    if (marketLogoutBusy.value) return
    marketLogoutBusy.value = true
    marketAuthBusy.value = true
    try {
      const token = await ensureBridgeToken()
      if (!token) throw new Error(t('market.pairRequired'))
      const res = await authedFetch('/market/oauth/logout', {
        method: 'POST',
      })
      if (!res.ok) {
        let detail = ''
        try {
          const body = await res.json() as { detail?: unknown; message?: unknown }
          const candidate = body.detail ?? body.message
          if (typeof candidate === 'string') detail = candidate.trim()
        } catch {
          // Fall back to a localized message when the response is not JSON.
        }
        throw new Error(detail || t('market.logoutFailed'))
      }
      stopMarketAuthPolling()
      stopMarketReadinessRetry()
      invalidateAccountSummaryRequests()
      marketAuth.value = { authenticated: false }
      marketAccountSummary.value = null
      window.dispatchEvent(new Event(MARKET_AUTH_CHANGED_EVENT))
      ElMessage.success(t('market.logoutSuccess'))
    } finally {
      marketLogoutBusy.value = false
      marketAuthBusy.value = false
    }
  }

  onBeforeUnmount(() => {
    stopMarketAuthPolling()
    stopMarketReadinessRetry()
    invalidateAccountSummaryRequests()
  })

  return {
    marketAuth,
    marketAuthCheck,
    marketAccountSummary,
    marketAccountSummaryBusy,
    marketAuthBusy,
    marketLogoutBusy,
    marketAuthDisplayName,
    marketAuthStateMessageKey,
    loadMarketAuthStatus,
    loadMarketAccountSummary,
    logoutMarketAccount,
    startMarketLogin,
    stopMarketAuthPolling,
  }
}
