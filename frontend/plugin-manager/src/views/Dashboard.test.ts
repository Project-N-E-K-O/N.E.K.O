// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, reactive } from 'vue'
import { ElMessage } from 'element-plus'
import Dashboard from './Dashboard.vue'
import type { GlobalMetrics, PluginMetrics, ServerInfo } from '@/types/api'

const routerPush = vi.hoisted(() => vi.fn().mockResolvedValue(undefined))
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: routerPush }),
}))

const apiPlugins = vi.hoisted(() => ({
  getServerInfo: vi.fn<() => Promise<ServerInfo>>(),
}))
vi.mock('@/api/plugins', () => apiPlugins)

const startTutorial = vi.hoisted(() => vi.fn().mockResolvedValue(undefined))
vi.mock('@/tutorialBootstrap', () => ({
  startPluginDashboardTutorial: startTutorial,
}))

type SummaryRow = { id: string; name: string; status: string }
const pluginStoreState = vi.hoisted(() => ({
  pluginSummaries: [] as SummaryRow[],
  pluginSummariesWithStatus: [] as SummaryRow[],
  pluginSummarySnapshotLoaded: false,
  pluginStatusSnapshotLoaded: false,
  fetchPluginSummaries: vi.fn().mockResolvedValue(undefined),
  fetchPluginStatus: vi.fn().mockResolvedValue('applied'),
}))
vi.mock('@/stores/plugin', () => ({
  usePluginStore: () => pluginStoreState,
}))

const metricsStoreState = vi.hoisted(() => ({
  allMetrics: [] as PluginMetrics[],
  fetchAllMetrics: vi.fn<() => Promise<{ metrics: PluginMetrics[]; global?: GlobalMetrics }>>(),
}))
vi.mock('@/stores/metrics', () => ({
  useMetricsStore: () => metricsStoreState,
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key} ${JSON.stringify(params)}` : key,
  }),
}))

const reactivePluginStore = reactive(pluginStoreState)
const reactiveMetricsStore = reactive(metricsStoreState)

async function flush() {
  for (let i = 0; i < 10; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

const apps: Array<ReturnType<typeof createApp>> = []

async function mountDashboard() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(Dashboard)
  app.component(
    'el-button',
    defineComponent({
      emits: ['click'],
      setup: (_, { slots, emit, attrs }) => () =>
        h(
          'button',
          {
            type: 'button',
            ...attrs,
            onClick: () => emit('click'),
          },
          slots.default?.(),
        ),
    }),
  )
  app.component(
    'el-icon',
    defineComponent({
      setup: (_, { slots, attrs }) => () => h('i', attrs, slots.default?.()),
    }),
  )
  app.component(
    'router-link',
    defineComponent({
      props: { to: { type: String, required: true } },
      setup: (props, { slots, attrs }) => () =>
        h('a', { ...attrs, href: props.to }, slots.default?.()),
    }),
  )
  app.mount(root)
  apps.push(app)
  await flush()
  return root
}

function setPlugins(rows: SummaryRow[]) {
  reactivePluginStore.pluginSummaries = rows
  reactivePluginStore.pluginSummariesWithStatus = rows
}

function makeMetric(
  pluginId: string,
  cpu: number,
  memoryMb: number,
  pid: number | null = 1000,
): PluginMetrics {
  return {
    plugin_id: pluginId,
    timestamp: '2026-12-08T10:00:00Z',
    pid,
    cpu_percent: cpu,
    memory_mb: memoryMb,
    memory_percent: 1.5,
    num_threads: 4,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.spyOn(ElMessage, 'error').mockImplementation(() => ({ close: () => {} }) as never)
  reactivePluginStore.pluginSummarySnapshotLoaded = false
  reactivePluginStore.pluginStatusSnapshotLoaded = false
  setPlugins([
    { id: 'alpha', name: 'Alpha Plugin', status: 'running' },
    { id: 'beta', name: 'Beta Plugin', status: 'running' },
    { id: 'gamma', name: 'Gamma Plugin', status: 'stopped' },
  ])
  reactiveMetricsStore.allMetrics = [
    makeMetric('beta', 1.2, 64),
    makeMetric('alpha', 8.4, 210),
  ]
  apiPlugins.getServerInfo.mockResolvedValue({
    sdk_version: '0.2.5',
    plugins_count: 3,
    time: '2026-12-08T14:25:36.000Z',
  })
  metricsStoreState.fetchAllMetrics.mockResolvedValue({
    metrics: reactiveMetricsStore.allMetrics,
    global: {
      total_cpu_percent: 9.6,
      total_memory_mb: 274,
      total_memory_percent: 4.2,
      total_threads: 12,
      active_plugins: 2,
    },
  })
})

afterEach(() => {
  for (const app of apps.splice(0)) app.unmount()
  document.body.innerHTML = ''
})

describe('Dashboard.vue (4A briefing layout)', () => {
  it('renders frameless header, server meta strip, all tutorial anchors, and 4-column KPI strip', async () => {
    const root = await mountDashboard()

    expect(root.querySelector('[data-yui-guide-id="plugin-dashboard-hero"]')).not.toBeNull()
    expect(root.querySelector('[data-yui-guide-id="plugin-dashboard-server"]')).not.toBeNull()
    expect(root.querySelector('[data-yui-guide-id="plugin-dashboard-guide-button"]')).not.toBeNull()
    expect(root.querySelector('[data-yui-guide-id="plugin-dashboard-stats"]')).not.toBeNull()
    expect(root.querySelector('[data-yui-guide-id="plugin-dashboard-metrics"]')).not.toBeNull()
    expect(root.querySelector('.dashboard-hero__title')?.textContent?.trim()).toBe('dashboard.title')
    expect(root.querySelector('.dashboard-hero')?.classList.contains('nk-card')).toBe(false)

    // Inline server status without pill badge
    expect(root.querySelector('.server-meta__status')?.textContent?.trim()).toBe('dashboard.serviceOnline')
    expect(root.querySelector('.server-meta__sdk')?.textContent?.trim()).toBe('SDK v0.2.5')

    // Unified 4-column KPI strip: running / stopped / total / crashed (muted at 0)
    const cells = Array.from(root.querySelectorAll('.stat-cell'))
    expect(cells).toHaveLength(4)
    expect(cells.map((c) => c.querySelector('.stat-cell__value')?.textContent?.trim())).toEqual([
      '2',
      '1',
      '3',
      '0',
    ])
    expect(cells[3]?.classList.contains('is-muted')).toBe(true)
    expect(cells[3]?.classList.contains('is-alert')).toBe(false)

    // No nested gauge cards or mini boxes remain
    expect(root.querySelectorAll('.gauge-card, .metric-mini')).toHaveLength(0)
  })

  it('points the tutorial at the developer center for runs and the server logs, which left the sidebar', async () => {
    const root = await mountDashboard()
    ;(root.querySelector('[data-yui-guide-id="plugin-dashboard-guide-button"]') as HTMLElement).click()
    await vi.waitFor(() => expect(startTutorial).toHaveBeenCalled())
    const steps = startTutorial.mock.calls.at(-1)![0].steps as Array<{ targetId: string; route?: string }>
    const at = (id: string) => steps.find((step) => step.targetId === id)
    // The only sidebar entry left to point at is the plugins one.
    expect(steps.filter((step) => step.targetId.startsWith('sidebar-')).map((step) => step.targetId)).toEqual(['sidebar-plugins'])
    expect(at('dev-center-runs')?.route).toBe('/dev')
    expect(at('dev-center-server-logs')?.route).toBe('/dev')
    // Their pages come right after, at the paths they always had.
    expect(steps[steps.indexOf(at('dev-center-runs')!) + 1]?.route).toBe('/runs')
    expect(steps[steps.indexOf(at('dev-center-server-logs')!) + 1]?.route).toBe('/logs/_server')
  })

  it('shows semantic warning inline alert when server info fails to load', async () => {
    apiPlugins.getServerInfo.mockRejectedValueOnce(new Error('offline'))
    const root = await mountDashboard()

    const alert = root.querySelector('.server-alert')
    expect(alert).not.toBeNull()
    expect(alert?.classList.contains('nk-accent-card--warn')).toBe(true)
    expect(alert?.textContent).toContain('dashboard.serviceOffline')
    expect(alert?.textContent).toContain('dashboard.failedToLoadServerInfo')
  })

  it('renders resource meters, top 5 consumers sorted by usage, and navigates on click', async () => {
    setPlugins([
      { id: 'p1', name: 'One', status: 'running' },
      { id: 'p2', name: 'Two', status: 'running' },
      { id: 'p3', name: 'Three', status: 'running' },
      { id: 'p4', name: 'Four', status: 'running' },
      { id: 'p5', name: 'Five', status: 'running' },
      { id: 'p6', name: 'Six', status: 'running' },
    ])
    reactiveMetricsStore.allMetrics = [
      makeMetric('p1', 0.0, 20),
      makeMetric('p2', 12.5, 90),
      makeMetric('p3', 0.0, 300),
      makeMetric('p4', 3.4, 50),
      makeMetric('p5', 0.0, 150),
      makeMetric('p6', 25.0, 1536),
    ]

    const root = await mountDashboard()

    expect(root.querySelector('.metrics-threads__value')?.textContent?.trim()).toBe('12')
    const rows = Array.from(root.querySelectorAll('.consumer-row'))
    expect(rows).toHaveLength(5)
    expect(rows.map((row) => row.querySelector('.consumer-row__name')?.textContent?.trim())).toEqual([
      'Six',
      'Two',
      'Four',
      'Three',
      'Five',
    ])
    expect(rows[0]?.querySelector('.consumer-row__cpu')?.textContent?.trim()).toBe('25.0%')
    expect(rows[0]?.querySelector('.consumer-row__mem')?.textContent?.trim()).toBe('1.5 GB')

    ;(rows[0] as HTMLButtonElement).click()
    expect(routerPush).toHaveBeenCalledWith('/plugins/p6')
  })

  it('shows calm empty text when no active plugin metrics exist', async () => {
    reactiveMetricsStore.allMetrics = []
    const root = await mountDashboard()

    expect(root.querySelectorAll('.consumer-row')).toHaveLength(0)
    expect(root.querySelector('.consumers-empty')?.textContent?.trim()).toBe(
      'dashboard.noActiveMetrics',
    )
  })

  it('highlights crashed plugins and renders quick navigation links', async () => {
    setPlugins([
      { id: 'ok-1', name: 'Healthy One', status: 'running' },
      { id: 'bad/1', name: 'Broken Bot', status: 'crashed' },
    ])

    const root = await mountDashboard()

    const crashedCell = root.querySelector('.stat-cell--crashed')
    expect(crashedCell?.classList.contains('is-alert')).toBe(true)
    expect(crashedCell?.classList.contains('is-muted')).toBe(false)

    expect(root.querySelector('.crashed-banner')?.textContent).toContain('dashboard.crashedAlert')
    expect(root.querySelector('.crashed-banner')?.textContent).toContain('"count":1')
    const crashedRow = root.querySelector('.crashed-row') as HTMLButtonElement | null
    expect(crashedRow?.textContent).toContain('Broken Bot')
    crashedRow?.click()
    expect(routerPush).toHaveBeenCalledWith('/plugins/bad%2F1')

    const links = Array.from(root.querySelectorAll('.quick-row')).map((el) =>
      el.getAttribute('href'),
    )
    expect(links).toEqual(['/plugins', '/plugins/_privacy', '/logs/_server'])
  })

  it('shows healthy status line when no plugin is crashed and refreshes all data on refresh click', async () => {
    const root = await mountDashboard()

    expect(root.querySelector('.crashed-banner')).toBeNull()
    expect(root.querySelector('.health-line__text')?.textContent?.trim()).toBe(
      'dashboard.allRunningWell',
    )

    vi.clearAllMocks()
    const refreshBtn = root.querySelector('.dashboard-hero__refresh') as HTMLButtonElement
    refreshBtn.click()
    await flush()

    expect(pluginStoreState.fetchPluginSummaries).toHaveBeenCalledWith(true)
    expect(pluginStoreState.fetchPluginStatus).toHaveBeenCalledWith(undefined, true)
    expect(apiPlugins.getServerInfo).toHaveBeenCalledTimes(1)
    expect(metricsStoreState.fetchAllMetrics).toHaveBeenCalledTimes(1)
  })

  it('does not show allRunningWell while loading, when fetch fails, or when a plugin has load_failed/source_missing', async () => {
    // 1. Pending initial load: shows loading state instead of green healthy hint
    let resolveSummaries!: () => void
    pluginStoreState.fetchPluginSummaries.mockImplementationOnce(
      () => new Promise<void>((resolve) => { resolveSummaries = resolve }),
    )
    setPlugins([{ id: 'alpha', name: 'Alpha', status: 'running' }])
    const pendingRoot = await mountDashboard()
    expect(pendingRoot.querySelector('.health-line--loading')?.textContent).toContain('common.loading')
    expect(pendingRoot.textContent).not.toContain('dashboard.allRunningWell')
    resolveSummaries()
    await flush()
    expect(pendingRoot.querySelector('.health-line__text')?.textContent?.trim()).toBe(
      'dashboard.allRunningWell',
    )

    // 1b. Zero plugins installed: shows noData instead of allRunningWell
    setPlugins([])
    const emptyRoot = await mountDashboard()
    expect(emptyRoot.querySelector('.health-line--empty')?.textContent).toContain('common.noData')
    expect(emptyRoot.textContent).not.toContain('dashboard.allRunningWell')

    // 2. Failed plugin status load: shows error state instead of green healthy hint,
    // and hides the stale error line while a manual retry is in flight.
    setPlugins([{ id: 'alpha', name: 'Alpha', status: 'running' }])
    pluginStoreState.fetchPluginStatus.mockResolvedValueOnce('failed')
    const failedRoot = await mountDashboard()
    expect(failedRoot.querySelector('.health-line--error')?.textContent).toContain('messages.fetchFailed')
    expect(failedRoot.textContent).not.toContain('dashboard.allRunningWell')

    let resolveRetryStatus!: (v: 'applied') => void
    pluginStoreState.fetchPluginStatus.mockImplementationOnce(
      () => new Promise<'applied'>((resolve) => { resolveRetryStatus = resolve }),
    )
    ;(failedRoot.querySelector('.dashboard-hero__refresh') as HTMLButtonElement).click()
    await flush()
    expect(failedRoot.querySelector('.health-line--loading')?.textContent).toContain('common.loading')
    expect(failedRoot.querySelector('.health-line--error')).toBeNull()
    resolveRetryStatus('applied')
    await flush()
    expect(failedRoot.querySelector('.health-line--error')).toBeNull()
    expect(failedRoot.querySelector('.health-line__text')?.textContent?.trim()).toBe(
      'dashboard.allRunningWell',
    )

    // 2b. Superseded full status load without an applied full snapshot: retries once cleanly
    reactivePluginStore.pluginStatusSnapshotLoaded = false
    pluginStoreState.fetchPluginStatus.mockClear()
    pluginStoreState.fetchPluginStatus
      .mockResolvedValueOnce('superseded')
      .mockResolvedValueOnce('applied')
    const supersededRecoveredRoot = await mountDashboard()
    expect(pluginStoreState.fetchPluginStatus).toHaveBeenCalledTimes(2)
    expect(pluginStoreState.fetchPluginStatus).toHaveBeenNthCalledWith(2, undefined, true)
    expect(supersededRecoveredRoot.querySelector('.health-line--error')).toBeNull()
    expect(supersededRecoveredRoot.querySelector('.health-line__text')?.textContent?.trim()).toBe(
      'dashboard.allRunningWell',
    )

    // 2b-fail. If the forced full retry also fails or stays unloaded, surface error and do not claim healthy
    reactivePluginStore.pluginStatusSnapshotLoaded = false
    pluginStoreState.fetchPluginStatus
      .mockResolvedValueOnce('superseded')
      .mockResolvedValueOnce('superseded')
    const supersededUnloadedRoot = await mountDashboard()
    expect(supersededUnloadedRoot.querySelector('.health-line--error')?.textContent).toContain(
      'messages.fetchFailed',
    )
    expect(supersededUnloadedRoot.textContent).not.toContain('dashboard.allRunningWell')

    // 2c. Superseded full status load WITH an applied full snapshot: succeeds cleanly
    reactivePluginStore.pluginStatusSnapshotLoaded = true
    pluginStoreState.fetchPluginStatus.mockResolvedValueOnce('superseded')
    const supersededLoadedRoot = await mountDashboard()
    expect(supersededLoadedRoot.querySelector('.health-line--error')).toBeNull()
    expect(supersededLoadedRoot.querySelector('.health-line__text')?.textContent?.trim()).toBe(
      'dashboard.allRunningWell',
    )
    reactivePluginStore.pluginStatusSnapshotLoaded = false

    // 3. load_failed / source_missing fault: surfaces combined banner + rows, plus fetch error when refresh fails
    setPlugins([
      { id: 'ok', name: 'Healthy', status: 'running' },
      { id: 'broken-load', name: 'Broken Loader', status: 'load_failed' },
      { id: 'missing-src', name: 'Missing Source', status: 'source_missing' },
    ])
    pluginStoreState.fetchPluginStatus.mockResolvedValueOnce('failed')
    const faultyRoot = await mountDashboard()
    expect(faultyRoot.textContent).not.toContain('dashboard.allRunningWell')
    expect(faultyRoot.querySelector('.health-line--error')?.textContent).toContain('messages.fetchFailed')
    expect(faultyRoot.querySelector('.crashed-banner__text')?.textContent).toContain('status.loadFailed')
    expect(faultyRoot.querySelector('.crashed-banner__text')?.textContent).toContain('status.sourceMissing')
    const faultRows = Array.from(faultyRoot.querySelectorAll('.crashed-row'))
    expect(faultRows).toHaveLength(2)
    expect(faultRows[0]?.textContent).toContain('Broken Loader')
    expect(faultRows[0]?.textContent).toContain('status.loadFailed')
    expect(faultRows[1]?.textContent).toContain('Missing Source')
    expect(faultRows[1]?.textContent).toContain('status.sourceMissing')

    // 4. Unknown plugin_id stays clickable while summaries are pending, then downgrades to static once summaries load
    setPlugins([])
    reactiveMetricsStore.allMetrics = [makeMetric('orphan-id', 9.9, 128)]
    let resolveOrphanSummaries!: () => void
    pluginStoreState.fetchPluginSummaries.mockImplementationOnce(
      () => new Promise<void>((resolve) => { resolveOrphanSummaries = resolve }),
    )
    const orphanRoot = await mountDashboard()
    expect(orphanRoot.querySelector('button.consumer-row')?.textContent).toContain('orphan-id')
    expect(orphanRoot.querySelector('div.consumer-row--static')).toBeNull()
    setPlugins([{ id: 'known', name: 'Known Plugin', status: 'running' }])
    resolveOrphanSummaries()
    await flush()
    expect(orphanRoot.querySelector('button.consumer-row')).toBeNull()
    expect(orphanRoot.querySelector('div.consumer-row--static')?.textContent).toContain('orphan-id')

    // 5. Re-entering Dashboard with already-loaded snapshots skips loading flicker
    reactivePluginStore.pluginSummarySnapshotLoaded = true
    reactivePluginStore.pluginStatusSnapshotLoaded = true
    pluginStoreState.fetchPluginSummaries.mockImplementationOnce(() => new Promise(() => {}))
    const cachedRoot = await mountDashboard()
    expect(cachedRoot.querySelector('.health-line--loading')).toBeNull()
    expect(cachedRoot.querySelector('.health-line__text')?.textContent?.trim()).toBe('dashboard.allRunningWell')
  })

  it('ignores stale initial fetchServerInfo failure after a newer manual refresh succeeds', async () => {
    let rejectInitial!: (err: Error) => void
    apiPlugins.getServerInfo
      .mockImplementationOnce(() => new Promise<ServerInfo>((_, reject) => { rejectInitial = reject }))
      .mockResolvedValueOnce({
        sdk_version: '0.3.9',
        plugins_count: 3,
        time: '2026-12-08T15:00:00.000Z',
      })

    const root = await mountDashboard()
    const refreshBtn = root.querySelector('.dashboard-hero__refresh') as HTMLButtonElement
    refreshBtn.click()
    await flush()

    expect(root.querySelector('.server-meta__status')?.textContent?.trim()).toBe('dashboard.serviceOnline')
    expect(root.querySelector('.server-meta__sdk')?.textContent?.trim()).toBe('SDK v0.3.9')

    // Now the stale initial request rejects; it must NOT flip online state back to offline
    rejectInitial(new Error('stale timeout'))
    await flush()

    expect(root.querySelector('.server-alert')).toBeNull()
    expect(root.querySelector('.server-meta__status')?.textContent?.trim()).toBe('dashboard.serviceOnline')
    expect(root.querySelector('.server-meta__sdk')?.textContent?.trim()).toBe('SDK v0.3.9')
  })
})
