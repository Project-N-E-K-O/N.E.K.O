// @vitest-environment happy-dom
import { beforeEach, describe, expect, it, vi } from 'vitest'

const store = vi.hoisted(() => ({
  ensurePluginListRegistrySynced: vi.fn(),
  fetchPluginSummaries: vi.fn(async () => undefined),
  ensurePluginStatus: vi.fn(async () => 'ok'),
  fetchPluginStatus: vi.fn(async () => 'ok'),
  syncRegistryAndFetchSummaries: vi.fn(async () => ({ warningMessage: '' })),
}))
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => store }))
vi.mock('element-plus', () => ({ ElMessage: { warning: vi.fn(), success: vi.fn(), error: vi.fn() }, ElMessageBox: { confirm: vi.fn() } }))
vi.mock('@/utils/request', () => ({ isRequestTimeout: () => false }))

import { claimInstalledView, installedView, refreshInstalled, releaseInstalledView, resetInstalledView } from './installedView'

const t = (key: string) => key

describe('the Installed tab’s shared state', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetInstalledView()
    installedView.pending = 0
  })

  it('does not show, on the next visit, a failure of a read that ended after the tab was left', async () => {
    let fail = (_error: Error) => {}
    store.ensurePluginListRegistrySynced.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject }))
    store.fetchPluginSummaries.mockRejectedValueOnce(new Error('offline'))
    claimInstalledView()
    const first = refreshInstalled('initial-open', t)
    expect(installedView.pending).toBe(1)
    releaseInstalledView()
    fail(new Error('offline'))
    await first
    expect(installedView.failed).toBe(false)
    // It still counts itself out.
    expect(installedView.pending).toBe(0)
  })

  it('shows the failure of a read while the tab is there', async () => {
    store.ensurePluginListRegistrySynced.mockRejectedValueOnce(new Error('offline'))
    store.fetchPluginSummaries.mockRejectedValueOnce(new Error('offline'))
    claimInstalledView()
    await refreshInstalled('initial-open', t)
    expect(installedView.failed).toBe(true)
    releaseInstalledView()
  })

  it('starts each visit clean, also when the last page is still fading out', () => {
    claimInstalledView()
    Object.assign(installedView, { query: 'mail', filter: 'error', drawer: 'packages', importOpen: true, failed: true, warning: 'partly' })
    // Back on the tab before the last page went: a second page comes while the first fades out.
    claimInstalledView()
    expect(installedView).toMatchObject({ query: '', filter: 'all', drawer: null, importOpen: false, failed: false, warning: '' })
    releaseInstalledView()
    releaseInstalledView()
  })

  it('keeps the read of the page still there when another one leaves', async () => {
    let fail = (_error: Error) => {}
    store.ensurePluginListRegistrySynced.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject }))
    store.fetchPluginSummaries.mockRejectedValueOnce(new Error('offline'))
    claimInstalledView()
    claimInstalledView()
    const read = refreshInstalled('initial-open', t)
    releaseInstalledView()
    fail(new Error('offline'))
    await read
    expect(installedView.failed).toBe(true)
    releaseInstalledView()
  })
})
