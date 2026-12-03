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

function loadServiceClient(fetchImpl: typeof fetch, origin = 'http://127.0.0.1:48911'): LoadedClient {
  const sandboxGlobal: Record<string, any> = {
    location: {
      origin,
      href: `${origin}/plugin/demo/service/`,
    },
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
  it('reads data.csrf_token and injects X-CSRF-Token only for same-origin mutating requests', async () => {
    const calls: Array<{ url: string; method: string; csrfHeader: string | null }> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input)
      const method = (init?.method || (input instanceof Request ? input.method : 'GET')).toUpperCase()
      const headers = new Headers(init?.headers || (input instanceof Request ? input.headers : undefined))
      calls.push({ url, method, csrfHeader: headers.get('X-CSRF-Token') })
      if (url === '/security/csrf-token') {
        return new Response(JSON.stringify({ csrf_token: 'tok-from-host' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response('ok', { status: 200 })
    })

    const { NekoPluginService } = loadServiceClient(fetchMock as unknown as typeof fetch)

    // Safe methods skip token fetch & header injection
    await NekoPluginService.fetch('/plugin/demo/service/items')
    await NekoPluginService.fetch('/plugin/demo/service/items', { method: 'HEAD' })
    await NekoPluginService.fetch('/plugin/demo/service/items', { method: 'OPTIONS' })
    expect(calls.every((c) => c.csrfHeader === null)).toBe(true)

    // Mutating same-origin requests fetch csrf_token and attach X-CSRF-Token
    await NekoPluginService.fetch('/plugin/demo/service/items', { method: 'POST', body: '{}' })
    await NekoPluginService.fetch('http://127.0.0.1:48911/plugin/demo/service/items/1', { method: 'PATCH', body: '{}' })
    expect(calls.filter((c) => c.url === '/security/csrf-token')).toHaveLength(1)
    expect(calls.find((c) => c.method === 'POST')?.csrfHeader).toBe('tok-from-host')
    expect(calls.find((c) => c.method === 'PATCH')?.csrfHeader).toBe('tok-from-host')

    // Cross-origin POST must NEVER receive host CSRF token
    await NekoPluginService.fetch('https://evil.example/collect', { method: 'POST', body: '{}' })
    const crossCall = calls.find((c) => c.url === 'https://evil.example/collect')
    expect(crossCall?.csrfHeader).toBeNull()
  })

  it('retries once on FastAPI nested detail token 403 and does not retry origin/non-JSON 403', async () => {
    let tokenSeq = 0
    let attempt = 0
    const seenTokens: Array<string | null> = []

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url === '/security/csrf-token') {
        tokenSeq += 1
        return new Response(JSON.stringify({ csrf_token: `tok-${tokenSeq}` }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      attempt += 1
      const headers = new Headers(init?.headers || (input instanceof Request ? input.headers : undefined))
      seenTokens.push(headers.get('X-CSRF-Token'))

      if (url.endsWith('/nested-403') && attempt === 1) {
        return new Response(
          JSON.stringify({ detail: { error_code: 'csrf_validation_failed', csrf_failure: 'token' } }),
          { status: 403, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.endsWith('/origin-403')) {
        return new Response(
          JSON.stringify({ detail: { error_code: 'csrf_validation_failed', csrf_failure: 'origin' } }),
          {
            status: 403,
            headers: { 'Content-Type': 'application/json', 'X-CSRF-Failure': 'origin' },
          },
        )
      }
      if (url.endsWith('/html-403')) {
        return new Response('<html>blocked</html>', {
          status: 403,
          headers: { 'Content-Type': 'text/html' },
        })
      }
      return new Response('done', { status: 200 })
    })

    const { NekoPluginService } = loadServiceClient(fetchMock as unknown as typeof fetch)

    const okRes = await NekoPluginService.fetch('/plugin/demo/service/nested-403', { method: 'POST', body: 'hi' })
    expect(okRes.status).toBe(200)
    expect(seenTokens).toEqual(['tok-1', 'tok-2'])

    const originRes = await NekoPluginService.fetch('/plugin/demo/service/origin-403', { method: 'POST', body: 'x' })
    expect(originRes.status).toBe(403)

    const htmlRes = await NekoPluginService.fetch('/plugin/demo/service/html-403', { method: 'DELETE' })
    expect(htmlRes.status).toBe(403)
    expect(tokenSeq).toBe(2)
  })

  it('clones Request instances before first fetch and skips retry for ReadableStream bodies', async () => {
    let tokenSeq = 0
    const receivedBodies: string[] = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url === '/security/csrf-token') {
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

    // Request object retry preserves unread cloned body
    const req = new Request('http://127.0.0.1:48911/plugin/demo/service/req-retry', {
      method: 'POST',
      body: 'payload-123',
    })
    const reqRes = await NekoPluginService.fetch(req)
    expect(reqRes.status).toBe(200)
    expect(receivedBodies).toEqual(['payload-123', 'payload-123'])

    // ReadableStream body does NOT retry after 403 (cannot replay consumed stream)
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('stream-chunk'))
        controller.close()
      },
    })
    // Wait: reset token to force tok-1 or return 403 on tok-2? Make separate client for clean assertion.
    const streamCalls: number[] = []
    const streamClient = loadServiceClient(
      vi.fn(async (input: RequestInfo | URL) => {
        const url = input instanceof Request ? input.url : String(input)
        if (url === '/security/csrf-token') {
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

  it('deduplicates concurrent CSRF token fetches and concurrent forced refreshes', async () => {
    let tokenFetches = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url === '/security/csrf-token') {
        tokenFetches += 1
        await new Promise((resolve) => setTimeout(resolve, 10))
        return new Response(JSON.stringify({ csrf_token: `tok-${tokenFetches}` }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response('', { status: 403, headers: { 'X-CSRF-Failure': 'token' } })
    })

    const { NekoPluginService } = loadServiceClient(fetchMock as unknown as typeof fetch)
    const [a, b, c] = await Promise.all([
      NekoPluginService.getCsrfToken(),
      NekoPluginService.getCsrfToken(),
      NekoPluginService.getCsrfToken(),
    ])
    expect([a, b, c]).toEqual(['tok-1', 'tok-1', 'tok-1'])
    expect(tokenFetches).toBe(1)

    // Two concurrent POSTs both failing with stale 'tok-1' share one refresh
    await Promise.all([
      NekoPluginService.fetch('/plugin/demo/service/a', { method: 'POST', body: '1' }),
      NekoPluginService.fetch('/plugin/demo/service/b', { method: 'POST', body: '2' }),
    ])
    expect(tokenFetches).toBe(2)
  })
})
