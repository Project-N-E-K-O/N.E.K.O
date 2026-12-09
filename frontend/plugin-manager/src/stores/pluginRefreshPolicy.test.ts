import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { usePluginStore } from './plugin'
import { getPlugin, getPlugins, getPluginSummaries, getPluginStatus, refreshPluginsRegistry, startPlugin } from '@/api/plugins'
import type { PluginMeta } from '@/types/api'

const translate = vi.hoisted(() => vi.fn(
  (key: string, params?: Record<string, unknown>) => `${key}${params ? JSON.stringify(params) : ''}`,
))

const locale = vi.hoisted(() => ({ value: 'zh-CN' }))
vi.mock('@/i18n', () => ({
  getLocale: () => locale.value,
  i18n: {
    global: {
      t: translate,
    },
  },
}))

vi.mock('@/api/plugins', () => ({
  getPlugin: vi.fn(),
  getPlugins: vi.fn(),
  getPluginSummaries: vi.fn(),
  getPluginStatus: vi.fn(),
  startPlugin: vi.fn(),
  stopPlugin: vi.fn(),
  reloadPlugin: vi.fn(),
  refreshPluginsRegistry: vi.fn(),
}))

function registryRefreshResult() {
  return {
    success: true,
    added: [],
    updated: [],
    removed: [],
    removed_running: [],
    unchanged: [],
    failed: [],
    scanned_count: 0,
  }
}

describe('plugin store registry refresh policy', () => {
  beforeEach(() => {
    locale.value = 'zh-CN'
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(getPlugins).mockResolvedValue({ plugins: [], message: '' })
    vi.mocked(getPlugin).mockImplementation(async (id: string) => plugin(id))
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [], message: '' })
    vi.mocked(getPluginStatus).mockResolvedValue({} as any)
    vi.mocked(startPlugin).mockResolvedValue({ success: true, plugin_id: 'demo', message: '' })
    vi.mocked(refreshPluginsRegistry).mockResolvedValue(registryRefreshResult())
  })

  it('runs the plugin list registry sync only once per manager window', async () => {
    const store = usePluginStore()

    const first = await store.ensurePluginListRegistrySynced()
    const second = await store.ensurePluginListRegistrySynced()

    expect(first?.registryRefreshed).toBe(true)
    expect(second).toBeNull()
    expect(store.pluginListRegistrySynced).toBe(true)
    expect(refreshPluginsRegistry).toHaveBeenCalledTimes(1)
    expect(getPluginSummaries).toHaveBeenCalledTimes(1)
  })

  it('does not reuse an in-flight list request from a different locale', async () => {
    let complete!: (value: any) => void
    vi.mocked(getPluginSummaries).mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
    const store = usePluginStore()
    const old = store.fetchPluginSummaries()
    locale.value = 'en-US'
    await store.ensurePluginSummaries()
    expect(getPluginSummaries).toHaveBeenCalledTimes(2)
    complete({ plugins: [plugin('stale')] })
    await old
    expect(store.pluginSummaries).toEqual([])
  })

  it('propagates failure when a superseded summary request is replaced by a failing request', async () => {
    let completeOld!: (value: any) => void
    let failReplacement!: (reason: Error) => void
    vi.mocked(getPluginSummaries)
      .mockImplementationOnce(() => new Promise(resolve => { completeOld = resolve }))
      .mockImplementationOnce(() => new Promise((_, reject) => { failReplacement = reject }))
    const store = usePluginStore()

    const old = store.fetchPluginSummaries()
    locale.value = 'en-US'
    const replacement = store.fetchPluginSummaries(true)

    // Old request settles first while replacement is still in flight; it must wait for replacement.
    completeOld({ plugins: [plugin('stale')] })
    failReplacement(new Error('replacement failed'))

    await expect(replacement).rejects.toThrow('replacement failed')
    await expect(old).rejects.toThrow('replacement failed')
    expect(store.pluginSummarySnapshotLoaded).toBe(false)
  })

  it('rejects a superseded summary request if its replacement already failed before it settles', async () => {
    let completeOld!: (value: any) => void
    vi.mocked(getPluginSummaries)
      .mockImplementationOnce(() => new Promise(resolve => { completeOld = resolve }))
      .mockRejectedValueOnce(new Error('early replacement failure'))
    const store = usePluginStore()

    const old = store.fetchPluginSummaries()
    locale.value = 'en-US'
    await expect(store.fetchPluginSummaries(true)).rejects.toThrow('early replacement failure')

    completeOld({ plugins: [plugin('stale')] })
    await expect(old).rejects.toThrow('early replacement failure')
    expect(store.pluginSummarySnapshotLoaded).toBe(false)
  })

  it('propagates the replacing summary failure directly instead of re-settling against a third refresh', async () => {
    let completeA!: (value: any) => void
    let failB!: (reason: Error) => void
    let completeC!: (value: any) => void
    vi.mocked(getPluginSummaries)
      .mockImplementationOnce(() => new Promise(resolve => { completeA = resolve }))
      .mockImplementationOnce(() => new Promise((_, reject) => { failB = reject }))
      .mockImplementationOnce(() => new Promise(resolve => { completeC = resolve }))
    const store = usePluginStore()

    const reqA = store.fetchPluginSummaries()
    locale.value = 'en-US'
    const reqB = store.fetchPluginSummaries(true)

    // A settles first and awaits B.
    completeA({ plugins: [plugin('stale-a')] })
    await Promise.resolve()

    // B fails while it is still the latest request; once B settles, a third refresh C starts.
    // A must propagate B's rejection immediately instead of re-entering catch and awaiting C.
    failB(new Error('b failed'))
    await Promise.resolve()
    locale.value = 'ja'
    const reqC = store.fetchPluginSummaries(true)

    await expect(reqB).rejects.toThrow('b failed')
    await expect(reqA).rejects.toThrow('b failed')

    completeC({ plugins: [plugin('fresh-c')], message: '' })
    await expect(reqC).resolves.toBeUndefined()
  })

  it('waits for an in-flight registry sync instead of rejecting superseded summary requests as failed', async () => {
    let completeOld!: (value: any) => void
    let completeLang!: (value: any) => void
    let completeRegistry!: (value: any) => void
    vi.mocked(getPluginSummaries)
      .mockImplementationOnce(() => new Promise(resolve => { completeOld = resolve }))
      .mockImplementationOnce(() => new Promise(resolve => { completeLang = resolve }))
      .mockResolvedValueOnce({ plugins: [plugin('fresh')], message: '' })
    vi.mocked(refreshPluginsRegistry).mockImplementationOnce(
      () => new Promise(resolve => { completeRegistry = resolve }),
    )
    const store = usePluginStore()

    const old = store.fetchPluginSummaries()
    locale.value = 'en-US'
    const langRefresh = store.fetchPluginSummaries(true)
    const sync = store.syncRegistryAndFetchSummaries()

    // Old request finishes while registry sync is still awaiting refreshPluginsRegistry.
    completeOld({ plugins: [plugin('stale-a')] })
    completeLang({ plugins: [plugin('stale-b')] })
    completeRegistry(registryRefreshResult())

    await expect(sync).resolves.toMatchObject({ registryRefreshed: true })
    await expect(old).resolves.toBeUndefined()
    await expect(langRefresh).resolves.toBeUndefined()
    expect(store.pluginSummaries.map(p => p.id)).toEqual(['fresh'])
    expect(store.pluginSummarySnapshotLoaded).toBe(true)
  })

  it('does not overwrite a fresh single status with an older full snapshot', async () => {
    let complete!: (value: any) => void
    vi.mocked(getPluginStatus)
      .mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
      .mockResolvedValueOnce({ status: 'running' } as any)
    const store = usePluginStore()
    const old = store.fetchPluginStatus()
    await store.fetchPluginStatus('demo')
    complete({ plugins: { demo: { status: 'stopped' } } })
    await old
    expect(store.pluginStatuses.demo?.status).toBe('running')
    expect(store.pluginStatusSnapshotLoaded).toBe(false)
  })

  it('marks explicit registry syncs as satisfying the first plugin list open', async () => {
    const store = usePluginStore()

    await store.syncRegistryAndFetchSummaries()
    const initialOpenResult = await store.ensurePluginListRegistrySynced()

    expect(initialOpenResult).toBeNull()
    expect(store.pluginListRegistrySynced).toBe(true)
    expect(refreshPluginsRegistry).toHaveBeenCalledTimes(1)
    expect(getPluginSummaries).toHaveBeenCalledTimes(1)
  })

  it('localizes unauthenticated registry refresh warnings', async () => {
    vi.mocked(refreshPluginsRegistry).mockRejectedValue({ response: { status: 401 } })
    const store = usePluginStore()

    const result = await store.syncRegistryAndFetchSummaries()

    expect(translate).toHaveBeenCalledWith('messages.pluginListRefreshUnauthenticated')
    expect(result.warningMessage).toBe('messages.pluginListRefreshUnauthenticated')
  })

  it('localizes partial registry refresh warnings', async () => {
    vi.mocked(refreshPluginsRegistry).mockResolvedValue({
      ...registryRefreshResult(),
      success: false,
      failed: [{ plugin_id: 'broken', config_path: 'broken/plugin.toml', error: 'bad entry' }],
    })
    const store = usePluginStore()

    const result = await store.syncRegistryAndFetchSummaries()

    expect(translate).toHaveBeenCalledWith('messages.pluginListRefreshPartial', {
      target: 'broken',
      error: 'bad entry',
    })
    expect(result.warningMessage).toBe(
      'messages.pluginListRefreshPartial{"target":"broken","error":"bad entry"}',
    )
  })

  it('localizes unauthorized registry refresh warnings', async () => {
    vi.mocked(refreshPluginsRegistry).mockRejectedValue({ response: { status: 403 } })
    const store = usePluginStore()

    const result = await store.syncRegistryAndFetchSummaries()

    expect(translate).toHaveBeenCalledWith('messages.pluginListRefreshForbidden')
    expect(result.warningMessage).toBe('messages.pluginListRefreshForbidden')
  })

  it('uses the unknown warning when a failure has no target', async () => {
    vi.mocked(refreshPluginsRegistry).mockResolvedValue({
      ...registryRefreshResult(),
      success: false,
      failed: [{ plugin_id: '', config_path: '', error: 'bad entry' }],
    })
    const store = usePluginStore()

    const result = await store.syncRegistryAndFetchSummaries()

    expect(translate).toHaveBeenCalledWith('messages.pluginListRefreshPartialUnknown')
    expect(result.warningMessage).toBe('messages.pluginListRefreshPartialUnknown')
  })

  it('uses the multiple-failure warning and config path target', async () => {
    vi.mocked(refreshPluginsRegistry).mockResolvedValue({
      ...registryRefreshResult(),
      success: false,
      failed: [
        { plugin_id: '', config_path: 'first/plugin.toml', error: 'first error' },
        { plugin_id: 'second', config_path: 'second/plugin.toml', error: 'second error' },
      ],
    })
    const store = usePluginStore()

    const result = await store.syncRegistryAndFetchSummaries()

    expect(translate).toHaveBeenCalledWith('messages.pluginListRefreshPartialMultiple', {
      count: 2,
      target: 'first/plugin.toml',
      error: 'first error',
    })
    expect(result.warningMessage).toBe(
      'messages.pluginListRefreshPartialMultiple{"count":2,"target":"first/plugin.toml","error":"first error"}',
    )
  })

  it('continues fetching the plugin list after a registry 404', async () => {
    vi.mocked(refreshPluginsRegistry).mockRejectedValue({ response: { status: 404 } })
    const store = usePluginStore()

    const result = await store.syncRegistryAndFetchSummaries({ preserveMessagesOn404: true })

    expect(translate).toHaveBeenCalledWith('messages.resourceNotFound')
    expect(result.warningMessage).toBe('messages.resourceNotFound')
    expect(getPluginSummaries).toHaveBeenCalledWith('zh-CN', { preserveMessagesOn404: true })
  })

  it('can defer lifecycle refreshes so batch operations refresh once afterward', async () => {
    const store = usePluginStore()

    await store.start('demo', { refresh: false })

    expect(startPlugin).toHaveBeenCalledWith('demo')
    expect(getPluginStatus).not.toHaveBeenCalled()
    expect(getPluginSummaries).not.toHaveBeenCalled()
  })

  it('reports a successful start even when the follow-up refresh fails', async () => {
    const store = usePluginStore()
    await store.fetchPluginSummaries()
    vi.mocked(getPluginSummaries).mockRejectedValueOnce(new Error('network down'))
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})

    await expect(store.start('demo')).resolves.toBeUndefined()

    expect(getPluginSummaries).toHaveBeenCalledTimes(2)
    expect(warn).toHaveBeenCalled()
    warn.mockRestore()
  })

  it('drops cached details of plugins missing from a fresh summary list', async () => {
    const store = usePluginStore()
    await store.fetchPluginDetail('kept')
    await store.fetchPluginDetail('removed')
    vi.mocked(getPluginSummaries).mockResolvedValueOnce({ plugins: [plugin('kept')], message: '' })

    await store.fetchPluginSummaries(true)

    expect(Object.keys(store.pluginDetails)).toEqual(['kept'])
  })

  it('does not restore a plugin removed by a summary when its detail returns later', async () => {
    let resolveRemoved!: (value: PluginMeta) => void
    vi.mocked(getPlugin).mockImplementation((id: string) => {
      if (id === 'removed') return new Promise(resolve => { resolveRemoved = resolve })
      return Promise.resolve(plugin(id))
    })
    const store = usePluginStore()
    const pending = store.fetchPluginDetail('removed')
    vi.mocked(getPluginSummaries).mockResolvedValueOnce({ plugins: [plugin('kept')], message: '' })

    await store.fetchPluginSummaries(true)
    resolveRemoved(plugin('removed', { name: 'stale' }))
    await pending

    expect(store.pluginDetails.removed).toBeUndefined()
    expect(store.getPluginById('removed')).toBeNull()
  })

  it('replaces an in-flight detail when the locale changes before it returns', async () => {
    let resolveOld!: (value: PluginMeta) => void
    vi.mocked(getPlugin).mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    const store = usePluginStore()
    const old = store.fetchPluginDetail('demo')
    locale.value = 'en-US'

    const refresh = store.refreshLoadedPluginData()
    resolveOld(plugin('demo', { name: '旧语言' }))
    await Promise.all([old, refresh])

    expect(store.getPluginById('demo')?.name).toBe('demo')
    expect(getPlugin).toHaveBeenCalledWith('demo', 'en-US')
  })

  it('serves a cached detail immediately and revalidates it in the background', async () => {
    const store = usePluginStore()
    await store.fetchPluginDetail('demo')
    let resolveFresh!: (value: PluginMeta) => void
    vi.mocked(getPlugin).mockImplementationOnce(() => new Promise(resolve => { resolveFresh = resolve }))

    const cached = await store.ensurePlugin('demo')
    expect(cached?.version).toBe('1.0.0')
    expect(getPlugin).toHaveBeenCalledTimes(2)

    resolveFresh(plugin('demo', { version: '2.0.0' }))
    await vi.waitFor(() => expect(store.getPluginById('demo')?.version).toBe('2.0.0'))
  })

  it('forgets a cached detail when neither detail route nor full list has the plugin', async () => {
    const store = usePluginStore()
    await store.fetchPluginDetail('gone')
    vi.mocked(getPlugin).mockRejectedValueOnce({ response: { status: 404 } })

    await store.fetchPluginDetail('gone', true)

    expect(store.pluginDetails).toEqual({})
  })

  it('reuses a fresh plugin snapshot and refetches it after the TTL', async () => {
    const store = usePluginStore()
    const initialNow = Date.now()
    const now = vi.spyOn(Date, 'now').mockReturnValue(initialNow)

    await store.ensurePluginSummaries()
    await store.ensurePluginSummaries()
    expect(getPluginSummaries).toHaveBeenCalledOnce()

    now.mockReturnValue(initialNow + 10_001)
    await store.ensurePluginSummaries()
    expect(getPluginSummaries).toHaveBeenCalledTimes(2)
    now.mockRestore()
  })

  it('reuses a fresh full status snapshot', async () => {
    const store = usePluginStore()
    await store.ensurePluginStatus()
    await store.ensurePluginStatus()

    expect(getPluginStatus).toHaveBeenCalledOnce()
    expect(store.pluginStatusSnapshotLoaded).toBe(true)
  })

  it('lets a forced status refresh supersede an older response', async () => {
    const store = usePluginStore()
    let resolveOld!: (value: any) => void
    vi.mocked(getPluginStatus)
      .mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve }))
      .mockResolvedValueOnce({ plugins: { fresh: { status: 'running' } } } as any)

    const oldRequest = store.fetchPluginStatus()
    const freshRequest = store.fetchPluginStatus(undefined, true)
    resolveOld({ plugins: { stale: { status: 'stopped' } } })
    await Promise.all([oldRequest, freshRequest])

    expect(store.pluginStatuses).toEqual({ fresh: { status: 'running' } })
  })
})

function plugin(id: string, overrides: Partial<PluginMeta> = {}): PluginMeta {
  return { id, name: id, description: '', version: '1.0.0', type: 'plugin', ...overrides }
}
