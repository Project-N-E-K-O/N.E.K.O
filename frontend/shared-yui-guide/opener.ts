function normalizeOrigin(value: string) {
  const normalizedValue = String(value || '').trim()
  if (!normalizedValue) {
    return ''
  }

  try {
    return new URL(normalizedValue).origin
  } catch {
    return ''
  }
}

function isLoopbackOrigin(origin: string) {
  try {
    const url = new URL(origin)
    const hostname = url.hostname.toLowerCase()
    return (
      (url.protocol === 'http:' || url.protocol === 'https:')
      && (
        hostname === 'localhost'
        || hostname === '127.0.0.1'
        || hostname === '::1'
      )
    )
  } catch {
    return false
  }
}

const OPENER_ORIGIN_QUERY_PARAM = 'yui_opener_origin'
const DEFAULT_LOCAL_OPENER_ORIGINS = [
  'http://127.0.0.1:48911',
  'http://localhost:48911',
  'https://127.0.0.1:48912',
  'https://localhost:48912',
] as const

/** Each takeover authenticates the original source and its exact target origin.
 * The learned reply origin belongs to this bridge, never to a different opener.
 */
export function createGuideOpener(defaultOrigin: string, allowedOrigins: string) {
  let openerMessageOrigin = ''
  const DEFAULT_OPENER_ORIGIN = normalizeOrigin(defaultOrigin)
  const ALLOWED_OPENER_ORIGINS = new Set(
    [
      allowedOrigins,
      DEFAULT_OPENER_ORIGIN,
      ...DEFAULT_LOCAL_OPENER_ORIGINS,
    ]
      .flatMap((value) => String(value || '').split(','))
      .map((value) => normalizeOrigin(value))
      .filter(Boolean),
  )

  function getQueryOpenerOrigin() {
    try {
      const params = new URLSearchParams(window.location.search || '')
      const origin = normalizeOrigin(params.get(OPENER_ORIGIN_QUERY_PARAM) || '')
      return origin && isLoopbackOrigin(origin) ? origin : ''
    } catch {
      return ''
    }
  }

  function getTrustedOpenerOrigin() {
    if (!window.opener || window.opener.closed) {
      return getQueryOpenerOrigin() || DEFAULT_OPENER_ORIGIN
    }

    try {
      const openerOrigin = window.opener.location.origin
      if (openerOrigin && (openerOrigin === window.location.origin || ALLOWED_OPENER_ORIGINS.has(openerOrigin))) {
        return openerOrigin
      }
    } catch {
      // Cross-origin opener access is expected here.
    }

    return getQueryOpenerOrigin() || DEFAULT_OPENER_ORIGIN
  }

  function getAllowedOpenerOrigins() {
    const origins = new Set<string>(ALLOWED_OPENER_ORIGINS)
    const queryOpenerOrigin = getQueryOpenerOrigin()
    const trustedOrigin = getTrustedOpenerOrigin()
    if (queryOpenerOrigin) {
      origins.add(queryOpenerOrigin)
    }
    if (trustedOrigin) {
      origins.add(trustedOrigin)
    }
    if (openerMessageOrigin) {
      origins.add(openerMessageOrigin)
    }
    return origins
  }

  function isAllowedOpenerEvent(event: MessageEvent) {
    if (!window.opener || window.opener.closed || event.source !== window.opener) {
      return false
    }

    const origin = typeof event.origin === 'string' ? event.origin : ''
    if (!origin) {
      return false
    }

    if (origin === window.location.origin) {
      openerMessageOrigin = origin
      return true
    }

    const allowedOrigins = getAllowedOpenerOrigins()
    if (!allowedOrigins.has(origin)) {
      return false
    }

    openerMessageOrigin = origin
    return true
  }

  return {
    accepts: isAllowedOpenerEvent,
    targetOrigin: () => openerMessageOrigin || getTrustedOpenerOrigin(),
  }
}
