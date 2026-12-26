// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ensureBridgeToken, fetchBridge } from './marketBridge'

function stubFetch(): void {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    if (String(input).startsWith('/market/bridge-token')) {
      return new Response(JSON.stringify({ bridge_token: 'tok' }), { status: 200 })
    }
    throw new TypeError('Failed to fetch')
  }))
}

afterEach(() => {
  localStorage.clear()
  vi.unstubAllGlobals()
})

describe('fetchBridge transport failures', () => {
  it('bounds the shared token fetch even without a caller deadline and retries after expiry', async () => {
    const deadline = new AbortController()
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValueOnce(deadline.signal)
    try {
      const network = vi.fn().mockImplementationOnce((_, init) => new Promise((_, reject) => {
        init.signal.addEventListener('abort', () => reject(new Error('timeout')))
      })).mockResolvedValueOnce(Response.json({ bridge_token: 'fresh' }))
      vi.stubGlobal('fetch', network)
      const first = ensureBridgeToken(true)
      expect(timeout).toHaveBeenCalledWith(8000)
      deadline.abort()
      await expect(first).resolves.toBe('')
      await expect(ensureBridgeToken()).resolves.toBe('fresh')
    } finally {
      timeout.mockRestore()
    }
  })

  it('aborts one token waiter without poisoning other requests', async () => {
    let finish!: (response: Response) => void
    const token = new Promise<Response>(resolve => { finish = resolve })
    const network = vi.fn(() => token)
    vi.stubGlobal('fetch', network)
    const shared = ensureBridgeToken(true)
    const controller = new AbortController()
    const waiting = fetchBridge('/market/install', { signal: controller.signal }, { throwOnTransportError: true })
    controller.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    finish(Response.json({ bridge_token: 'tok' }))
    await expect(shared).resolves.toBe('tok')
    expect(network).toHaveBeenCalledTimes(1)
  })

  it('uses the same deadline while refreshing a rejected token', async () => {
    const controller = new AbortController()
    let finish!: (response: Response) => void
    const network = vi.fn().mockResolvedValueOnce(Response.json({ bridge_token: 'old' }))
      .mockResolvedValueOnce(new Response(null, { status: 403 }))
      .mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve }))
    vi.stubGlobal('fetch', network)
    await ensureBridgeToken(true)
    const waiting = fetchBridge('/market/installed', { signal: controller.signal })
    await vi.waitFor(() => expect(network).toHaveBeenCalledTimes(3))
    controller.abort()
    await expect(waiting).resolves.toBeNull()
    finish(Response.json({ bridge_token: 'new' }))
    await ensureBridgeToken()
    expect(network).toHaveBeenCalledTimes(3)
  })

  it('reports a rejected fetch as null by default', async () => {
    stubFetch()
    await expect(fetchBridge('/market/installed')).resolves.toBeNull()
  })

  it('rethrows a rejected fetch when the caller asks for it', async () => {
    stubFetch()
    // Install callers read `null` as "pairing required"; a network failure
    // must stay distinguishable so their manual-download fallback still runs.
    await expect(
      fetchBridge('/market/install', { method: 'POST' }, { throwOnTransportError: true }),
    ).rejects.toThrow('Failed to fetch')
  })
})

describe('fetchBridge token privacy', () => {
  it('sends Authorization Bearer header without ?token= or localStorage persistence', async () => {
    const calls: Array<{ url: string; auth: string | null }> = []
    let tokenSeq = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url === '/market/bridge-token') {
          tokenSeq += 1
          return new Response(JSON.stringify({ bridge_token: `tok-${tokenSeq}` }), {
            status: 200,
          })
        }
        const headers = new Headers(init?.headers)
        calls.push({ url, auth: headers.get('Authorization') })
        if (calls.length === 1) {
          return new Response(JSON.stringify({ detail: 'expired' }), { status: 403 })
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )

    localStorage.setItem('neko_bridge_token', 'stale-local-storage-token')
    const token = await ensureBridgeToken(true)
    expect(token).toBe('tok-1')
    expect(localStorage.getItem('neko_bridge_token')).toBeNull()

    const res = await fetchBridge('/market/installed', undefined, { authorizationHeader: false })
    expect(res?.status).toBe(200)
    expect(calls).toEqual([
      { url: '/market/installed', auth: 'Bearer tok-1' },
      { url: '/market/installed', auth: 'Bearer tok-2' },
    ])
    expect(localStorage.getItem('neko_bridge_token')).toBeNull()
  })

  it('ignores localStorage access errors while purging legacy bridge tokens', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input) === '/market/bridge-token') {
          return new Response(JSON.stringify({ bridge_token: 'tok-fresh' }), { status: 200 })
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )
    const removeSpy = vi.spyOn(localStorage, 'removeItem').mockImplementation(() => {
      throw new DOMException('Blocked', 'SecurityError')
    })

    try {
      await expect(ensureBridgeToken(true)).resolves.toBe('tok-fresh')
      expect(removeSpy).toHaveBeenCalledWith('neko_bridge_token')
    } finally {
      removeSpy.mockRestore()
    }
  })
})
