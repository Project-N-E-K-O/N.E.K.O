import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'

const SERVICE_JS_PATH = resolve(__dirname, '../../../../../../static/plugin-ui-sdk/service.js')
const SERVICE_JS_SOURCE = readFileSync(SERVICE_JS_PATH, 'utf-8')

type LoadedClient = {
  NekoPluginService: {
    getCsrfToken: (opts?: { forceRefresh?: boolean }) => Promise<string>
    fetch: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>
  }
}

function loadServiceClient(
  fetchImpl: typeof fetch,
  origin = 'http://127.0.0.1:48911',
  baseURI?: string,
): LoadedClient {
  const sandboxGlobal: Record<string, any> = {
    location: {
      origin,
      href: `${origin}/plugin/demo/service/`,
    },
    document: baseURI ? { baseURI } : undefined,
    fetch: fetchImpl,
    Headers,
    Request,
    Response,
    ReadableStream,
    URL,
  }
  const fn = new Function('window', 'globalThis', `${SERVICE_JS_SOURCE}; return window.NekoPluginService;`)
  const client = fn(sandboxGlobal, sandboxGlobal)
  return { NekoPluginService: client }
}

describe('static/plugin-ui-sdk/service.js', () => {
  it('reads data.csrf_token, injects X-CSRF-Token only for same-origin mutating requests, and preserves caller RequestInit', async () => {
    const calls: Array<{
      url: string
      method: string
      csrfHeader: string | null
      mode: RequestMode | undefined
      redirect: RequestRedirect | undefined
    }> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input)
      const method = (init?.method || (input instanceof Request ? input.method : 'GET')).toUpperCase()
      const headers = new Headers(init?.headers || (input instanceof Request ? input.headers : undefined))
      calls.push({
        url,
        method,
        csrfHeader: headers.get('X-CSRF-Token'),
        mode: init?.mode,
        redirect: init?.redirect,
      })
      if (url === 'http://127.0.0.1:48911/security/csrf-token') {
        return new Response(JSON.stringify({ csrf_token: 'tok-from-host' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response('ok', { status: 200 })
    })

    const { NekoPluginService } = loadServiceClient(fetchMock as unknown as typeof fetch)

    // Safe methods skip token fetch & header injection and resolve against location.href
    await NekoPluginService.fetch('/plugin/demo/service/items')
    await NekoPluginService.fetch('/plugin/demo/service/items', { method: 'HEAD' })
    await NekoPluginService.fetch('/plugin/demo/service/items', { method: 'OPTIONS' })
    expect(calls.every((c) => c.csrfHeader === null && c.mode === undefined)).toBe(true)

    // Mutating same-origin requests fetch csrf_token, default mode='same-origin' when omitted,
    // and preserve explicit caller RequestInit (`mode` / `redirect`) when provided.
    await NekoPluginService.fetch('/plugin/demo/service/items', { method: 'POST', body: '{}' })
    await NekoPluginService.fetch('http://127.0.0.1:48911/plugin/demo/service/items/1', {
      method: 'PATCH',
      body: '{}',
      mode: 'cors',
      redirect: 'manual',
    })
    await NekoPluginService.fetch('http://127.0.0.1:48911/plugin/demo/service/oauth/start', {
      method: 'DELETE',
      redirect: 'manual',
    })
    expect(calls.filter((c) => c.url === 'http://127.0.0.1:48911/security/csrf-token')).toHaveLength(1)
    const postCall = calls.find((c) => c.method === 'POST')
    expect(postCall?.csrfHeader).toBe('tok-from-host')
    expect(postCall?.mode).toBe('same-origin')
    expect(postCall?.url).toBe('http://127.0.0.1:48911/plugin/demo/service/items')
    const patchCall = calls.find((c) => c.method === 'PATCH')
    expect(patchCall?.csrfHeader).toBe('tok-from-host')
    expect(patchCall?.mode).toBe('cors')
    expect(patchCall?.redirect).toBe('manual')
    const deleteManualRedirectCall = calls.find((c) => c.method === 'DELETE')
    expect(deleteManualRedirectCall?.csrfHeader).toBe('tok-from-host')
    expect(deleteManualRedirectCall?.mode).toBeUndefined()
    expect(deleteManualRedirectCall?.redirect).toBe('manual')

    // Cross-origin POST must NEVER receive host CSRF token
    await NekoPluginService.fetch('https://evil.example/collect', { method: 'POST', body: '{}' })
    const crossCall = calls.find((c) => c.url === 'https://evil.example/collect')
    expect(crossCall?.csrfHeader).toBeNull()
    expect(crossCall?.mode).toBeUndefined()
  })

  it('respects document.baseURI so cross-origin <base href> relative paths never receive CSRF token', async () => {
    const calls: Array<{ url: string; csrfHeader: string | null }> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input)
      const headers = new Headers(init?.headers || (input instanceof Request ? input.headers : undefined))
      calls.push({ url, csrfHeader: headers.get('X-CSRF-Token') })
      if (url === 'http://127.0.0.1:48911/security/csrf-token') {
        return new Response(JSON.stringify({ csrf_token: 'tok-base' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response('ok', { status: 200 })
    })

    const { NekoPluginService } = loadServiceClient(
      fetchMock as unknown as typeof fetch,
      'http://127.0.0.1:48911',
      'https://cdn.example/app/',
    )
    await NekoPluginService.fetch('api/save', { method: 'POST', body: '{}' })
    expect(calls).toEqual([{ url: 'https://cdn.example/app/api/save', csrfHeader: null }])
  })

  it('retries only on host X-CSRF-Failure=token header, never on spoofable JSON body', async () => {
    let tokenSeq = 0
    let attempt = 0
    const seenTokens: Array<string | null> = []

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url.endsWith('/security/csrf-token')) {
        tokenSeq += 1
        return new Response(JSON.stringify({ csrf_token: `tok-${tokenSeq}` }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      attempt += 1
      const headers = new Headers(init?.headers || (input instanceof Request ? input.headers : undefined))
      seenTokens.push(headers.get('X-CSRF-Token'))

      if (url.endsWith('/host-token-403') && attempt === 1) {
        return new Response(
          JSON.stringify({ detail: { error_code: 'csrf_validation_failed', csrf_failure: 'token' } }),
          { status: 403, headers: { 'Content-Type': 'application/json', 'X-CSRF-Failure': 'token' } },
        )
      }
      if (url.endsWith('/upstream-spoof-403')) {
        return new Response(
          JSON.stringify({ detail: { error_code: 'csrf_validation_failed', csrf_failure: 'token' } }),
          { status: 403, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.endsWith('/origin-403')) {
        return new Response(
          JSON.stringify({ detail: { error_code: 'csrf_validation_failed', csrf_failure: 'origin' } }),
          { status: 403, headers: { 'Content-Type': 'application/json', 'X-CSRF-Failure': 'origin' } },
        )
      }
      return new Response('done', { status: 200 })
    })

    const { NekoPluginService } = loadServiceClient(fetchMock as unknown as typeof fetch)

    const okRes = await NekoPluginService.fetch('/plugin/demo/service/host-token-403', { method: 'POST', body: 'hi' })
    expect(okRes.status).toBe(200)
    expect(seenTokens).toEqual(['tok-1', 'tok-2'])

    const spoofRes = await NekoPluginService.fetch('/plugin/demo/service/upstream-spoof-403', { method: 'POST', body: 'x' })
    expect(spoofRes.status).toBe(403)

    const originRes = await NekoPluginService.fetch('/plugin/demo/service/origin-403', { method: 'POST', body: 'x' })
    expect(originRes.status).toBe(403)
    expect(tokenSeq).toBe(2)
  })

  it('clones Request instances before first fetch and skips retry for ReadableStream bodies', async () => {
    let tokenSeq = 0
    const receivedBodies: string[] = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url.endsWith('/security/csrf-token')) {
        tokenSeq += 1
        return new Response(JSON.stringify({ csrf_token: `tok-${tokenSeq}` }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (input instanceof Request) {
        receivedBodies.push(await input.text())
      }
      const headers = new Headers(init?.headers || (input instanceof Request ? input.headers : undefined))
      if (headers.get('X-CSRF-Token') === 'tok-1') {
        return new Response('', { status: 403, headers: { 'X-CSRF-Failure': 'token' } })
      }
      return new Response('ok', { status: 200 })
    })

    const { NekoPluginService } = loadServiceClient(fetchMock as unknown as typeof fetch)

    const req = new Request('http://127.0.0.1:48911/plugin/demo/service/req-retry', {
      method: 'POST',
      body: 'payload-123',
    })
    const reqRes = await NekoPluginService.fetch(req)
    expect(reqRes.status).toBe(200)
    expect(receivedBodies).toEqual(['payload-123', 'payload-123'])

    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('stream-chunk'))
        controller.close()
      },
    })
    const streamCalls: number[] = []
    const streamClient = loadServiceClient(
      vi.fn(async (input: RequestInfo | URL) => {
        const url = input instanceof Request ? input.url : String(input)
        if (url.endsWith('/security/csrf-token')) {
          return new Response(JSON.stringify({ csrf_token: 'tok-stream' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          })
        }
        streamCalls.push(1)
        return new Response('', { status: 403, headers: { 'X-CSRF-Failure': 'token' } })
      }) as unknown as typeof fetch,
    )
    const streamRes = await streamClient.NekoPluginService.fetch('/plugin/demo/service/upload', {
      method: 'POST',
      body: stream,
    })
    expect(streamRes.status).toBe(403)
    expect(streamCalls).toHaveLength(1)
  })

  it('deduplicates concurrent CSRF token fetches and prevents stale initial fetch from overwriting forceRefresh', async () => {
    let resolveInitial!: (res: Response) => void
    let fetchCount = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url.endsWith('/security/csrf-token')) {
        fetchCount += 1
        if (fetchCount === 1) {
          return new Promise<Response>((res) => {
            resolveInitial = res
          })
        }
        return new Response(JSON.stringify({ csrf_token: 'tok-forced-new' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response('ok', { status: 200 })
    })

    const { NekoPluginService } = loadServiceClient(fetchMock as unknown as typeof fetch)
    const p1 = NekoPluginService.getCsrfToken()
    const p2 = NekoPluginService.getCsrfToken()
    // forceRefresh starts and completes BEFORE the initial fetch resolves
    const forced = await NekoPluginService.getCsrfToken({ forceRefresh: true })
    expect(forced).toBe('tok-forced-new')

    resolveInitial(new Response(JSON.stringify({ csrf_token: 'tok-stale-old' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    const [r1, r2] = await Promise.all([p1, p2])
    expect(r1).toBe('tok-forced-new')
    expect(r2).toBe('tok-forced-new')
    expect(await NekoPluginService.getCsrfToken()).toBe('tok-forced-new')
    expect(fetchCount).toBe(2)
  })
})
