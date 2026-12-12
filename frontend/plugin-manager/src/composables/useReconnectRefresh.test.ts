// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { useConnectionStore } from '@/stores/connection'
import { usePluginStore, type PluginStatusRefreshResult } from '@/stores/plugin'
import { getPlugin, getPluginStatus, getPluginSummaries } from '@/api/plugins'
import { useReconnectRefresh } from './useReconnectRefresh'

/**
 * The titlebar's "Refresh" is gone (the plugin list keeps one in its "More" menu). What it was
 * needed for most, catching up after the plugin service was away, now happens by itself.
 */

vi.mock('@/i18n', () => ({ getLocale: () => 'en-US', i18n: { global: { t: (key: string) => key } } }))
vi.mock('@/api/plugins', () => ({
  getPlugins: vi.fn(), getPlugin: vi.fn(), getPluginSummaries: vi.fn(), getPluginStatus: vi.fn(),
  startPlugin: vi.fn(), stopPlugin: vi.fn(), reloadPlugin: vi.fn(), reloadAllPlugins: vi.fn(),
  refreshPluginsRegistry: vi.fn(), setPluginAutoStart: vi.fn(),
}))

let cleanup = () => {}
async function flush() { for (let i = 0; i < 20; i++) { await Promise.resolve(); await nextTick() } }
function mountShell() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(defineComponent({ setup() { useReconnectRefresh(); return () => null } }))
  const pinia = createPinia()
  setActivePinia(pinia)
  app.use(pinia)
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  return { connection: useConnectionStore(), plugins: usePluginStore() }
}

beforeEach(() => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [], message: '' })
  vi.mocked(getPluginStatus).mockResolvedValue({ plugins: {} } as never)
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  vi.spyOn(console, 'error').mockImplementation(() => {})
})
afterEach(() => { cleanup(); cleanup = () => {}; vi.restoreAllMocks(); vi.useRealTimers() })

describe('after the plugin service comes back', () => {
  it('reads the plugins and whether they run again, once', async () => {
    const { connection, plugins } = mountShell()
    plugins.pluginDetails = { demo: { id: 'demo', name: 'Old' } } as never
    vi.mocked(getPlugin).mockResolvedValue({ id: 'demo', name: 'New' } as never)
    connection.forceDisconnected()
    await flush()
    expect(getPluginStatus).not.toHaveBeenCalled()
    connection.markConnected()
    await flush()
    expect(getPlugin).toHaveBeenCalledTimes(1)
    expect(getPluginStatus).toHaveBeenCalledTimes(1)
    expect(plugins.pluginDetails.demo?.name).toBe('New')
    // Answering again while connected reads nothing more.
    connection.markConnected()
    await flush()
    expect(getPluginStatus).toHaveBeenCalledTimes(1)
  })

  it('reads nothing at start, nor while the service is only failing', async () => {
    const { connection } = mountShell()
    connection.markConnected()
    connection.markDisconnected()
    await flush()
    expect(getPluginSummaries).not.toHaveBeenCalled()
    expect(getPluginStatus).not.toHaveBeenCalled()
  })

  it('keeps what is shown when the second read fails, and says nothing in the page', async () => {
    const { connection, plugins } = mountShell()
    plugins.pluginStatuses = { demo: { status: 'running' } } as never
    vi.mocked(getPluginSummaries).mockRejectedValue(new Error('offline'))
    vi.mocked(getPluginStatus).mockRejectedValue(new Error('offline'))
    connection.forceDisconnected()
    await flush()
    connection.markConnected()
    await flush()
    expect(plugins.pluginStatuses.demo?.status).toBe('running')
    expect(console.warn).toHaveBeenCalled()
  })
})

describe('the plugin store behind it', () => {
  it('still rejects metadata refresh for callers that need to handle a partial failure', async () => {
    const store = usePluginStore()
    store.pluginDetails = { first: { id: 'first' }, second: { id: 'second' } } as never
    vi.mocked(getPlugin).mockResolvedValueOnce({ id: 'first' } as never)
      .mockRejectedValueOnce(new Error('second detail offline'))
    await expect(store.refreshLoadedPluginData()).rejects.toMatchObject({
      successfulRequests: 1, message: 'second detail offline',
    })
  })

  it('keeps background failures and timeouts resolved with an explicit failed result', async () => {
    const store = usePluginStore()
    vi.mocked(getPluginStatus).mockRejectedValueOnce(new Error('offline'))
    await expect(store.fetchPluginStatus()).resolves.toBe('failed')
    vi.useFakeTimers()
    vi.mocked(getPluginStatus).mockReturnValue(new Promise(() => {}))
    const pending = store.fetchPluginStatus()
    await vi.advanceTimersByTimeAsync(15_000)
    await expect(pending).resolves.toBe('failed')
  })

  it('settles a superseded request at its own timeout without invalidating the fresh snapshot', async () => {
    vi.useFakeTimers()
    const store = usePluginStore()
    vi.mocked(getPluginStatus).mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValueOnce({ plugins: { demo: { status: 'running' } } } as never)
    const old = store.fetchPluginStatus()
    await store.fetchPluginStatus(undefined, true)
    let oldResult: PluginStatusRefreshResult | undefined
    void old.then(result => { oldResult = result })
    await vi.advanceTimersByTimeAsync(15_000)
    expect(oldResult).toBe('superseded')
    expect(store.pluginStatuses.demo?.status).toBe('running')
    expect(store.pluginStatusSnapshotLoaded).toBe(true)
  })
})
