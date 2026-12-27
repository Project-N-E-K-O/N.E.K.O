import type { RouteLocationRaw, Router } from 'vue-router'

export type CommissionDetailTab = 'overview' | 'trace' | 'diff' | 'plan' | 'artifacts'
export type FamiliarSpaceTab = 'familiars' | 'activity' | 'rules' | 'notes' | 'reviews' | 'preferences'

export interface PowerDetailRef {
  page: 'commission' | 'familiar' | 'agency' | 'plugin'
  commission?: string
  familiar?: string
  plugin?: string
  project?: string
  tab?: CommissionDetailTab | FamiliarSpaceTab
}

const OPENER_ORIGIN_QUERY_PARAM = 'yui_opener_origin'
const NAVIGATE_POWER_MESSAGE_TYPE = 'neko:navigate_power'
const DASHBOARD_READY_MESSAGE_TYPE = 'neko:power_dashboard_ready'
const DASHBOARD_UNLOADING_MESSAGE_TYPE = 'neko:power_dashboard_unloading'
/** Asked of a window that is there, with every press on the main page (`requestOpenedWindowRestore` of static/common_dialogs.js). */
const RESTORE_WINDOW_MESSAGE_TYPE = 'neko:restore-window'
const SAFE_ID_PATTERN = /^[A-Za-z0-9._-]{1,128}$/
const CONTROL_CHAR_PATTERN = /[\u0000-\u001f\u007f]/
const COMMISSION_TABS = new Set<string>(['overview', 'trace', 'diff', 'plan', 'artifacts'])
const FAMILIAR_TABS = new Set<string>(['familiars', 'activity', 'rules', 'notes', 'reviews', 'preferences'])

const DEFAULT_LOCAL_OPENER_ORIGINS = [
  'http://127.0.0.1:48911',
  'http://localhost:48911',
  'https://127.0.0.1:48912',
  'https://localhost:48912',
] as const

function normalizeOrigin(value: string): string {
  const trimmed = String(value || '').trim()
  if (!trimmed) return ''
  try {
    return new URL(trimmed).origin
  } catch {
    return ''
  }
}

export function isLoopbackOrigin(origin: string): boolean {
  try {
    const url = new URL(origin)
    const hostname = url.hostname.toLowerCase()
    return (
      (url.protocol === 'http:' || url.protocol === 'https:')
      && (hostname === 'localhost' || hostname === '127.0.0.1' || hostname === '::1' || hostname === '[::1]')
    )
  } catch {
    return false
  }
}

function getAllowedOpenerOrigins(): Set<string> {
  const configured = [
    import.meta.env.VITE_YUI_TUTORIAL_ALLOWED_OPENER_ORIGINS || '',
    import.meta.env.VITE_YUI_TUTORIAL_OPENER_ORIGIN || '',
    ...DEFAULT_LOCAL_OPENER_ORIGINS,
  ]
  return new Set(
    configured
      .flatMap((value) => String(value || '').split(','))
      .map((value) => normalizeOrigin(value))
      .filter(Boolean),
  )
}

function readQueryOpenerOrigin(search: string): string {
  try {
    const params = new URLSearchParams(search || '')
    const origin = normalizeOrigin(params.get(OPENER_ORIGIN_QUERY_PARAM) || '')
    if (!origin) return ''
    if (isLoopbackOrigin(origin) || origin === window.location.origin || getAllowedOpenerOrigins().has(origin)) {
      return origin
    }
    return ''
  } catch {
    return ''
  }
}

export function resolveTrustedOpenerOrigin(search: string = window.location.search): string {
  const fromQuery = readQueryOpenerOrigin(search)
  if (fromQuery) return fromQuery

  if (window.opener && !window.opener.closed) {
    try {
      const sameOrigin = normalizeOrigin(window.opener.location?.origin || '')
      if (sameOrigin && (sameOrigin === window.location.origin || getAllowedOpenerOrigins().has(sameOrigin))) {
        return sameOrigin
      }
    } catch {
      // Cross-origin opener cannot be read directly; rely on yui_opener_origin or allowlist.
    }
  }

  return normalizeOrigin(import.meta.env.VITE_YUI_TUTORIAL_OPENER_ORIGIN || '')
}

function sanitizeSafeId(value: unknown): string {
  if (typeof value !== 'string') return ''
  const trimmed = value.trim()
  if (/^\.+$/.test(trimmed)) return ''
  return SAFE_ID_PATTERN.test(trimmed) ? trimmed : ''
}

function sanitizeProject(value: unknown): string {
  if (typeof value !== 'string') return ''
  const trimmed = value.trim()
  if (!trimmed || trimmed.length > 128) return ''
  if (trimmed.includes('..') || CONTROL_CHAR_PATTERN.test(trimmed)) return ''
  return trimmed
}

export function resolvePowerDeepLinkLocation(rawRef: unknown): RouteLocationRaw | null {
  if (!rawRef || typeof rawRef !== 'object') return null
  const ref = rawRef as Record<string, unknown>

  if (ref.page === 'commission') {
    const commissionId = sanitizeSafeId(ref.commission)
    const tab = typeof ref.tab === 'string' && COMMISSION_TABS.has(ref.tab) ? ref.tab : ''
    if (!commissionId) {
      return { path: '/familiars/commissions' }
    }
    return {
      path: `/familiars/commissions/${encodeURIComponent(commissionId)}`,
      query: tab && tab !== 'overview' ? { tab } : {},
    }
  }

  if (ref.page === 'familiar') {
    const query: Record<string, string> = {}
    const project = sanitizeProject(ref.project)
    const familiar = sanitizeSafeId(ref.familiar)
    const tab = typeof ref.tab === 'string' && FAMILIAR_TABS.has(ref.tab) ? ref.tab : ''
    if (project) query.project = project
    if (familiar) query.familiar = familiar
    if (tab) query.tab = tab
    return { path: '/familiars/space', query }
  }

  // Its own window, and what was said with one familiar there. With nobody named it stays at what it shows.
  if (ref.page === 'agency') {
    const familiar = sanitizeSafeId(ref.familiar)
    return familiar ? { path: `/agency/s/${encodeURIComponent(familiar)}` } : null
  }

  if (ref.page === 'plugin') {
    const pluginId = sanitizeSafeId(ref.plugin)
    if (!pluginId || pluginId.startsWith('_')) {
      return { path: '/plugins' }
    }
    return { path: `/plugins/${encodeURIComponent(pluginId)}` }
  }

  return null
}

/**
 * Install the cross-origin opener bridge for NekoPower deep links:
 * 1. Announces readiness (`neko:power_dashboard_ready`) to the verified opener
 *    so `AgentHUD.openPowerWindow(ref)` learns this console's exact origin.
 * 2. Accepts `{ type: 'neko:navigate_power', ref }` by where it comes from: the
 *    trusted opener origin (`yui_opener_origin` / same-origin / allowlist), or
 *    another page of this machine where this one is on it. Not by
 *    `window.opener`: the console finds the agency's window by its name and is
 *    its opener from then on, while the main page still has its own handle.
 *    It switches Vue Router in place without reloading.
 */
export function initPowerDeepLinkBridge(router: Router): () => void {
  const latchedOrigin = resolveTrustedOpenerOrigin(window.location.search)
  const allowedFallbackOrigins = getAllowedOpenerOrigins()

  const isOriginAuthorized = (origin: string): boolean => {
    const normalized = normalizeOrigin(origin)
    if (!normalized) return false
    if (isLoopbackOrigin(normalized) && isLoopbackOrigin(window.location.origin)) return true
    if (latchedOrigin) return normalized === latchedOrigin
    return normalized === window.location.origin || allowedFallbackOrigins.has(normalized)
  }

  const handleMessage = (event: MessageEvent) => {
    if (!isOriginAuthorized(event.origin)) return
    const data = event.data as { type?: unknown; ref?: unknown } | null
    if (data?.type === RESTORE_WINDOW_MESSAGE_TYPE && event.source !== window.opener) {
      // Whoever has hold of this window and is its opener no more was not told that it is there: the console may have opened it again while it loaded.
      ;(event.source as Window | null)?.postMessage({ type: DASHBOARD_READY_MESSAGE_TYPE }, event.origin)
      return
    }
    if (!data || data.type !== NAVIGATE_POWER_MESSAGE_TYPE) return
    const target = resolvePowerDeepLinkLocation(data.ref)
    if (!target) return
    void router.push(target)
  }

  const notifyOpener = (type: string) => {
    if (!window.opener || window.opener.closed || !latchedOrigin) return
    try {
      window.opener.postMessage({ type }, latchedOrigin)
    } catch {
      // Best-effort handshake; opener falls back to navigation when unreachable.
    }
  }

  const handlePageHide = () => {
    notifyOpener(DASHBOARD_UNLOADING_MESSAGE_TYPE)
  }

  const handlePageShow = (event: PageTransitionEvent) => {
    if (event.persisted) {
      notifyOpener(DASHBOARD_READY_MESSAGE_TYPE)
    }
  }

  window.addEventListener('message', handleMessage)
  window.addEventListener('pagehide', handlePageHide)
  window.addEventListener('pageshow', handlePageShow)

  notifyOpener(DASHBOARD_READY_MESSAGE_TYPE)

  return () => {
    window.removeEventListener('message', handleMessage)
    window.removeEventListener('pagehide', handlePageHide)
    window.removeEventListener('pageshow', handlePageShow)
  }
}
