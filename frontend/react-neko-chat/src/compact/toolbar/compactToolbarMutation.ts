let cachedFallbackCsrfToken = '';

export function resetCachedToolbarCsrfTokenForTest(): void {
  cachedFallbackCsrfToken = '';
}

async function resolveMutationCsrfHeaders(forceRefresh: boolean): Promise<Record<string, string>> {
  const security = typeof window !== 'undefined' ? window.nekoLocalMutationSecurity : undefined;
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
    const resp = await fetch('/api/config/page_config', {
      cache: 'no-store',
      signal: AbortSignal.timeout(10_000),
    });
    const cfg = resp.ok ? await resp.json() as Record<string, unknown> : null;
    const token = cfg && typeof cfg.autostart_csrf_token === 'string' ? cfg.autostart_csrf_token : '';
    if (token) {
      cachedFallbackCsrfToken = token;
      return { 'X-CSRF-Token': token };
    }
  } catch { /* guarded POST will surface rejection */ }
  return {};
}

// A CSRF rejection happens before the mutation. Only replay bodies that fetch can encode again.
type ToolbarMutationInit = {
  method: 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  onCsrfFailure?: 'retry' | 'refresh-only';
  beforeSend?: () => void;
  timeoutMs?: number;
  credentials?: RequestCredentials;
  headers?: Record<string, string>;
  body?: string | FormData;
};

export async function toolbarMutationFetch(
  url: string,
  { onCsrfFailure = 'retry', beforeSend, timeoutMs, ...init }: ToolbarMutationInit,
): Promise<Response> {
  const send = async (forceRefresh: boolean) => {
    const csrfHeaders = await resolveMutationCsrfHeaders(forceRefresh);
    beforeSend?.();
    // Start a fresh deadline after token resolution, including on a CSRF retry.
    const signal = timeoutMs === undefined ? undefined : AbortSignal.timeout(timeoutMs);
    return fetch(url, { ...init, signal, headers: { ...init.headers, ...csrfHeaders } });
  };
  const response = await send(false);
  if (response.status !== 403 || typeof response.clone !== 'function') return response;
  try {
    const body = await response.clone().json() as Record<string, unknown>;
    if (!body || body.error_code !== 'csrf_validation_failed') return response;
  } catch {
    return response;
  }
  if (onCsrfFailure === 'refresh-only') {
    await resolveMutationCsrfHeaders(true);
    return response;
  }
  return send(true);
}
