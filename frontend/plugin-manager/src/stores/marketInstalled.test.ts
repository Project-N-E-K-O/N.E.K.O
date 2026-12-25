import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { reactive } from 'vue'
import { fetchBridge } from '@/api/marketBridge'
import { useMarketInstalledStore } from './marketInstalled'

const pluginState = reactive({ registryRevision: 0 })
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => pluginState }))
vi.mock('@/api/marketBridge', () => ({ fetchBridge: vi.fn() }))
const first = {
  plugin_id: 'demo',
  effective_source: 'market',
  effective_version: '1.0.0',
  latest_install_source: {
    plugin_market_id: '15',
    channel: 'stable',
    version: '1.0.0',
    package_url: 'https://example/demo.zip',
  },
}
const response = (installed: unknown[]) =>
  new Response(JSON.stringify({ installed }), { status: 200 })
function deferred<T>() {
  let resolve!: (value: T) => void
  return {
    promise: new Promise<T>((r) => {
      resolve = r
    }),
    resolve: (value: T) => resolve(value),
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  pluginState.registryRevision = 0
})

describe('shared installed market projection', () => {
  it('prefers the Market record, then the repository ID, then the slug', async () => {
    const store = useMarketInstalledStore()
    const manual = (plugin_id: string) => ({ plugin_id, effective_source: 'manual' })
    vi.mocked(fetchBridge).mockResolvedValueOnce(response([manual('slug'), manual('repo_id'), first]))
    await store.ensureFresh()
    const item = { id: 15, slug: 'slug', github_repo: 'owner/N.E.K.O_plugin_repo_id' }
    expect(store.getInstalledState(item)?.plugin_id).toBe('demo')
    expect(store.getInstalledState({ ...item, id: 42 })?.plugin_id).toBe('repo_id')
    expect(store.getInstalledState({ id: 42, slug: 'slug' })?.plugin_id).toBe('slug')
  })

  it('releases the shared request and allows retry after a timeout', async () => {
    const deadline = new AbortController()
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValueOnce(deadline.signal)
    try {
      vi.mocked(fetchBridge).mockImplementationOnce((_, init) => new Promise((_, reject) => {
        init!.signal!.addEventListener('abort', () => reject(new Error('deadline')))
      }))
      const store = useMarketInstalledStore()
      const waiting = store.ensureFresh()
      deadline.abort()
      await expect(waiting).resolves.toBeNull()
      expect(store.loading).toBe(false)
      expect(store.stale).toBe(true)
      vi.mocked(fetchBridge).mockResolvedValueOnce(response([first]))
      await expect(store.ensureFresh()).resolves.toHaveLength(1)
    } finally {
      timeout.mockRestore()
    }
  })

  it.each([true, false])('isolates callers when the handoff starts first: %s', async (handoffFirst) => {
    const request = deferred<Response>()
    vi.mocked(fetchBridge).mockReturnValueOnce(request.promise)
    const store = useMarketInstalledStore()
    const deadline = new AbortController()
    const handoff = () => store.ensureFresh({ signal: deadline.signal })
    const firstWait = handoffFirst ? handoff() : store.ensureFresh()
    const secondWait = handoffFirst ? store.ensureFresh() : handoff()
    deadline.abort()
    await expect(handoffFirst ? firstWait : secondWait).resolves.toBeNull()
    expect(store.loading).toBe(true)
    expect(vi.mocked(fetchBridge).mock.calls[0]![1]?.signal?.aborted).toBe(false)
    request.resolve(response([first]))
    await expect(handoffFirst ? secondWait : firstWait).resolves.toHaveLength(1)
    expect(fetchBridge).toHaveBeenCalledTimes(1)
  })

  it('deduplicates a snapshot request and indexes market and runtime identities separately', async () => {
    const request = deferred<Response | null>()
    vi.mocked(fetchBridge).mockReturnValue(request.promise)
    const store = useMarketInstalledStore()
    const a = store.ensureFresh()
    const b = store.ensureFresh({ force: true })
    expect(fetchBridge).toHaveBeenCalledTimes(1)
    request.resolve(response([first, { plugin_id: '15', effective_version: '9.0.0' }]))
    await Promise.all([a, b])
    expect(store.getInstalledState({ id: 15, slug: 'elsewhere' })?.installed_version).toBe('1.0.0')
    expect(store.getInstalledState({ id: 20, slug: '15' })?.installed_version).toBe('9.0.0')
    expect(store.loaded).toBe(true)
    expect(store.stale).toBe(false)
    await store.ensureFresh()
    expect(fetchBridge).toHaveBeenCalledTimes(1)
  })

  it('invalidates without a mounted market, then replaces the snapshot after an uninstall', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(response([first]))
      .mockResolvedValueOnce(response([]))
    const store = useMarketInstalledStore()
    await store.ensureFresh()
    pluginState.registryRevision += 1
    expect(store.stale).toBe(true)
    expect(store.loaded).toBe(true)
    expect(store.entries).toHaveLength(1)
    expect(fetchBridge).toHaveBeenCalledTimes(1)
    await store.ensureFresh()
    expect(store.entries).toEqual([])
    expect(store.getInstalledState({ id: 15 })).toBeUndefined()
    expect(store.stale).toBe(false)
  })

  it('preserves the successful snapshot and stays retryable after a failed refresh', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(response([first]))
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce(response([]))
    const store = useMarketInstalledStore()
    await store.ensureFresh()
    pluginState.registryRevision += 1
    expect(await store.ensureFresh()).toBeNull()
    expect(store.loaded).toBe(true)
    expect(store.stale).toBe(true)
    expect(store.entries[0]?.installed_version).toBe('1.0.0')
    await store.ensureFresh()
    expect(store.entries).toEqual([])
    expect(store.stale).toBe(false)
  })

  it('retains the snapshot after a malformed successful response', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(response([first]))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ error: 'missing installed projection' }))
      )
    const store = useMarketInstalledStore()
    await store.ensureFresh()
    expect(await store.ensureFresh({ force: true })).toBeNull()
    expect(store.entries[0]?.installed_version).toBe('1.0.0')
    expect(store.loaded).toBe(true)
    expect(store.stale).toBe(true)
  })

  it('rejects malformed installed entries without erasing the last snapshot', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(response([first]))
      .mockResolvedValueOnce(response([null]))
    const store = useMarketInstalledStore()
    await store.ensureFresh()
    await expect(store.ensureFresh({ force: true })).resolves.toBeNull()
    expect(store.entries[0]?.installed_version).toBe('1.0.0')
    expect(store.loaded).toBe(true)
    expect(store.stale).toBe(true)
    expect(store.loading).toBe(false)
  })

  it('does not consider a first failed request an empty loaded snapshot', async () => {
    vi.mocked(fetchBridge).mockRejectedValueOnce(new Error('offline'))
    const store = useMarketInstalledStore()
    expect(await store.ensureFresh()).toBeNull()
    expect(store.loaded).toBe(false)
    expect(store.stale).toBe(true)
    expect(store.loading).toBe(false)
  })

  it('rejects a pre-invalidation response after a newer snapshot has succeeded', async () => {
    const old = deferred<Response | null>()
    const current = deferred<Response | null>()
    vi.mocked(fetchBridge).mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise)
    const store = useMarketInstalledStore()
    const pendingOld = store.ensureFresh()
    pluginState.registryRevision += 1
    const pendingCurrent = store.ensureFresh()
    current.resolve(response([]))
    await pendingCurrent
    old.resolve(response([first]))
    expect(await pendingOld).toBeNull()
    expect(store.entries).toEqual([])
    expect(store.stale).toBe(false)
  })

  it('keeps loading the current request when a superseded request finishes first', async () => {
    const old = deferred<Response | null>()
    const current = deferred<Response | null>()
    vi.mocked(fetchBridge).mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise)
    const store = useMarketInstalledStore()
    const pendingOld = store.ensureFresh()
    pluginState.registryRevision += 1
    const pendingCurrent = store.ensureFresh()
    old.resolve(response([first]))
    await pendingOld
    expect(store.loading).toBe(true)
    expect(store.loaded).toBe(false)
    expect(store.stale).toBe(true)
    current.resolve(response([]))
    await pendingCurrent
    expect(store.loading).toBe(false)
    expect(store.stale).toBe(false)
  })
})
