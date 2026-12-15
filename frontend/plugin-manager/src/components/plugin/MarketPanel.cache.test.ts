// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, inject, nextTick, provide, reactive, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import MarketPanel from './MarketPanel.vue'
import { fetchBridge } from '@/api/marketBridge'
import { forgetHandoff, saveHandoff, storedHandoff } from '@/utils/marketInstallRecovery'
import { fetchMarketCatalog, isMarketAvailable } from '@/api/market'
import { marketView } from '@/components/plugin/console/marketView'

const pluginState = reactive({
  registryRevision: 0,
  pluginSummariesWithStatus: [] as { id: string }[],
  fetchPluginSummaries: vi.fn(async () => undefined),
  syncRegistryAndFetchSummaries: vi.fn(async () => undefined),
})
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => pluginState }))
vi.mock('@/stores/pluginUpdates', () => ({
  usePluginUpdatesStore: () => ({ completedUpgrades: 0, check: vi.fn() }),
}))
const userPref = reactive({ channel: 'stable' as 'stable' | 'beta' })
vi.mock('@/stores/userPreference', () => ({ useUserPreferenceStore: () => userPref }))
const installTask = vi.hoisted(() => ({
  running: false, owner: null, done: false, reservation: null as string | null, task: null, context: null,
  percent: 0, cancelling: false, overtime: false, stageLabelKey: 'market.installStage.pending',
  track: vi.fn(async () => ({ ok: false, aborted: true })),
  stored: vi.fn(() => null as unknown),
  reserve: vi.fn(() => true),
  release: vi.fn(),
  stillKnown: vi.fn<(taskId: string) => Promise<boolean>>(async () => true),
  events: [] as string[],
}))
vi.mock('@/stores/marketInstallTask', () => ({
  useMarketInstallTaskStore: () => reactive(installTask),
  storedMarketTask: () => installTask.stored(),
  storedTaskStillKnown: (taskId: string) => installTask.stillKnown(taskId),
}))
vi.mock('@/api/marketBridge', () => ({
  fetchBridge: vi.fn(),
  ensureBridgeToken: vi.fn(),
  readErrorCode: vi.fn(),
  MARKET_AUTH_CHANGED_EVENT: 'neko-market-auth-changed',
}))
vi.mock('@/api/marketFeedback', () => ({
  fetchMarketFeedback: vi.fn(async () => ({ by_plugin: [] })),
}))
vi.mock('@/api/market', () => ({
  fetchMarketCatalog: vi.fn(),
  fetchMarketPluginVersions: vi.fn(async () => []),
  getMarketUrl: vi.fn(async () => 'https://market.example'),
  isMarketAvailable: vi.fn(async () => true),
}))
vi.mock('@/composables/useGithubMirrorSource', () => ({
  useGithubMirrorSource: () => ({ ensureDownloadPreferences: vi.fn() }),
}))
vi.mock('@/i18n', () => ({ messageKeyReady: vi.fn(async (key: string) => key) }))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: { count?: unknown }) => (values && typeof values === 'object' && 'count' in values ? `${key}:${values.count}` : key),
    te: () => false,
  }),
}))
const workbench = vi.hoisted(() => ({ filterText: null as unknown as { value: string } }))
vi.mock('@/composables/useMarketWorkbench', async () => {
  const { ref, computed } = await import('vue')
  return {
    useMarketWorkbench: (plugins: { value: { name: string }[] }) => {
      const filterText = ref('')
      workbench.filterText = filterText
      return {
        filterText,
        selectedGroupIds: ref(['all']),
        layoutMode: ref('compact'),
        groupCounts: ref({}),
        filteredItems: computed(() =>
          plugins.value.filter((plugin) => plugin.name.includes(filterText.value))
        ),
      }
    },
  }
})
vi.mock('@/components/plugin/console/MarketTile.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      props: ['action'],
      setup: (props) => () =>
        h('span', { 'data-testid': 'market-action' }, `${props.action.installed}:${props.action.kind}`),
    }),
  }
})
vi.mock('@/components/console/ConsoleEmpty.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      props: ['text'],
      setup: (props) => () => h('div', { class: 'market-empty', 'data-description': props.text }),
    }),
  }
})

const installed = {
  plugin_id: 'demo',
  effective_source: 'market',
  effective_version: '1.0.0',
  market_installed: true,
  latest_install_source: {
    plugin_market_id: '1',
    channel: 'stable',
    version: '1.0.0',
    package_url: 'https://example/demo.zip',
  },
}
const response = (entries: unknown[]) =>
  new Response(JSON.stringify({ installed: entries }), { status: 200 })
let cleanup = () => {}
async function flush() {
  for (let i = 0; i < 30; i++) {
    await Promise.resolve()
    await nextTick()
  }
}
function mount() {
  const active = ref(true)
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(
    defineComponent({ setup: () => () => h(MarketPanel, { active: active.value }) })
  )
  const pinia = createPinia()
  setActivePinia(pinia)
  app.use(pinia)
  app.config.warnHandler = () => {}
  app.component('ElDialog', { render: () => null })
  // The categories and the sort, as plain controls.
  app.component('ElRadioGroup', defineComponent({
    props: { modelValue: String },
    emits: ['update:modelValue'],
    setup: (props, { slots, emit }) => {
      provide('pick', (value: string) => emit('update:modelValue', value))
      return () => h('div', { 'data-testid': 'categories', 'data-value': props.modelValue }, slots.default?.())
    },
  }))
  app.component('ElRadioButton', defineComponent({
    props: { value: String },
    setup: (props, { slots }) => {
      const pick = inject<(value: string) => void>('pick')
      return () => h('button', { 'data-category': props.value, onClick: () => pick?.(props.value!) }, slots.default?.())
    },
  }))
  app.component('ElSelect', defineComponent({
    props: { modelValue: String },
    emits: ['update:modelValue', 'change'],
    setup: (props, { emit }) => () => h('select', {
      'data-testid': 'sort', value: props.modelValue,
      onChange: (event: Event) => { const value = (event.target as HTMLSelectElement).value; emit('update:modelValue', value); emit('change', value) },
    }, ['created_at', 'download_count', 'rating_average', 'name'].map((value) => h('option', { value }, value))),
  }))
  app.mount(root)
  cleanup = () => {
    app.unmount()
    root.remove()
  }
  return {
    root,
    active,
    action: () => root.querySelector('[data-testid="market-action"]')?.textContent,
    cardCount: () => root.querySelectorAll('[data-testid="market-action"]').length,
    sectionCount: () => root.querySelector('[data-testid="market-count"]')?.textContent?.split(':')[1],
    emptyDescription: () =>
      root.querySelector('.market-empty')?.getAttribute('data-description'),
  }
}
beforeEach(() => {
  vi.clearAllMocks()
  pluginState.registryRevision = 0
  pluginState.pluginSummariesWithStatus = []
  userPref.channel = 'stable'
  vi.mocked(fetchMarketCatalog).mockResolvedValue([
    { id: '1', slug: 'demo', name: 'Demo', version: '2.0.0', has_release: true },
  ] as never)
  vi.mocked(fetchBridge).mockResolvedValue(response([installed]))
})
afterEach(() => {
  cleanup()
  cleanup = () => {}
})

describe('market installed state across a page that is kept', () => {
  it('withholds the install action until the initial local projection can be read', async () => {
    vi.mocked(fetchBridge).mockResolvedValueOnce(null)
    const ui = mount()
    await flush()
    expect(ui.action()).toBe('false:unavailable')
    const retry = ui.root.querySelector<HTMLButtonElement>('[role="alert"] button')
    expect(retry).not.toBeNull()
    retry!.click()
    await flush()
    expect(ui.action()).toBe('true:upgrade')
    expect(ui.root.querySelector('[role="alert"] button')).toBeNull()
  })

  it('revalidates an invalidated installed projection when the populated drawer reopens', async () => {
    const ui = mount()
    await flush()
    expect(ui.action()).toBe('true:upgrade')
    ui.active.value = false
    await flush()
    vi.mocked(fetchBridge).mockResolvedValue(response([]))
    pluginState.registryRevision += 1
    await flush()
    expect(fetchBridge).toHaveBeenCalledTimes(1)
    ui.active.value = true
    await flush()
    expect(ui.action()).toBe('false:install')
    expect(fetchBridge).toHaveBeenCalledTimes(2)
    expect(fetchMarketCatalog).toHaveBeenCalledTimes(1)
  })

  it('retains its successful projection on a failed reopen and retries on the next reopen', async () => {
    const ui = mount()
    await flush()
    ui.active.value = false
    await flush()
    pluginState.registryRevision += 1
    vi.mocked(fetchBridge).mockResolvedValueOnce(null)
    ui.active.value = true
    await flush()
    expect(ui.action()).toBe('true:upgrade')
    ui.active.value = false
    await flush()
    vi.mocked(fetchBridge).mockResolvedValueOnce(response([]))
    ui.active.value = true
    await flush()
    expect(ui.action()).toBe('false:install')
    expect(fetchBridge).toHaveBeenCalledTimes(3)
    expect(fetchMarketCatalog).toHaveBeenCalledTimes(1)
  })

  it('refreshes the active market after registry reconciliation', async () => {
    const ui = mount()
    await flush()
    vi.mocked(fetchBridge).mockResolvedValue(response([]))
    pluginState.registryRevision += 1
    await flush()
    expect(ui.action()).toBe('false:install')
    expect(fetchBridge).toHaveBeenCalledTimes(2)
  })
})

describe('market pagination', () => {
  it('pages the filtered catalog instead of filtering each catalog page', async () => {
    // 匹配项全部排在目录末尾：按页过滤时第一页会是空的
    const catalog = Array.from({ length: 30 }, (_, i) => ({
      id: String(i),
      slug: `plugin-${i}`,
      name: i >= 20 ? `match-${i}` : `other-${i}`,
      version: '1.0.0',
      has_release: true,
    }))
    vi.mocked(fetchMarketCatalog).mockResolvedValue(catalog as never)
    const ui = mount()
    await flush()
    expect(ui.cardCount()).toBe(12)
    expect(ui.sectionCount()).toBe('30')

    workbench.filterText.value = 'match-'
    await flush()
    expect(ui.cardCount()).toBe(10)
    expect(ui.sectionCount()).toBe('10')
    expect(fetchMarketCatalog).toHaveBeenCalledTimes(1)
  })

  it('drops the old channel catalog while the new one loads', async () => {
    const ui = mount()
    await flush()
    expect(ui.cardCount()).toBe(1)

    let resolveCatalog: (value: unknown) => void = () => {}
    vi.mocked(fetchMarketCatalog).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveCatalog = resolve
      }) as never
    )
    userPref.channel = 'beta'
    await flush()
    expect(fetchMarketCatalog).toHaveBeenLastCalledWith(expect.objectContaining({ channel: 'beta' }))
    expect(ui.cardCount()).toBe(0)

    resolveCatalog([{ id: '2', slug: 'beta-demo', name: 'Beta', version: '2.0.0', has_release: true }])
    await flush()
    expect(ui.cardCount()).toBe(1)
  })

  it('shows the retry state when a channel refresh fails', async () => {
    const ui = mount()
    await flush()
    vi.mocked(fetchMarketCatalog).mockResolvedValueOnce(null)
    userPref.channel = 'beta'
    await flush()
    expect(ui.cardCount()).toBe(0)
    expect(ui.emptyDescription()).toBe('market.empty.loadFailed')
  })
})

describe('the market head', () => {
  it('is not changed by a page that left before it heard whether the market is set up', async () => {
    let answerFirst!: (available: boolean) => void
    vi.mocked(isMarketAvailable).mockImplementationOnce(() => new Promise((resolve) => { answerFirst = resolve }))
    mount()
    await flush()
    cleanup()
    mount()
    await flush()
    expect(marketView.available).toBe(true)
    answerFirst(false)
    await flush()
    expect(marketView.available).toBe(true)
    expect(installTask.reserve).toHaveBeenCalledTimes(0)
  })
})

describe('an install that was running when the window was reloaded', () => {
  it.each(['resume', 'leave', 'superseded'])('reserves before probing an old submission and releases once (%s)', async action => {
    const requestId = 'd'.repeat(32)
    const replacement = 'e'.repeat(32)
    const context = { pluginId: '1', name: 'Demo', mode: 'install' as const, toVersion: '2.0.0' }
    saveHandoff({ requestId, taskId: 'old', context, savedAt: 0 }, 'panel')
    let answer!: (known: boolean) => void
    installTask.stillKnown.mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    try {
      mount()
      await flush()
      expect(installTask.stillKnown).toHaveBeenCalledWith('old')
      expect(installTask.reserve).toHaveBeenCalledExactlyOnceWith('panel')
      expect(installTask.release).not.toHaveBeenCalled()
      expect(installTask.track).not.toHaveBeenCalled()
      if (action === 'leave') cleanup()
      if (action === 'superseded') saveHandoff({ requestId: replacement, context }, 'panel')
      answer(true)
      await flush()
      if (action === 'resume') expect(installTask.track).toHaveBeenCalledExactlyOnceWith('old', context, 'panel', true)
      else expect(installTask.track).not.toHaveBeenCalled()
      expect(installTask.reserve).toHaveBeenCalledTimes(1)
      expect(installTask.release).toHaveBeenCalledExactlyOnceWith('panel')
      expect(storedHandoff('panel')?.requestId).toBe(action === 'superseded' ? replacement : requestId)
    } finally {
      forgetHandoff(requestId, 'panel')
      forgetHandoff(replacement, 'panel')
    }
  })

  it.each([true, false])('checks an expired request before polling its task (known=%s)', async known => {
    const requestId = 'c'.repeat(32)
    const context = { pluginId: '1', name: 'Demo', mode: 'install' as const, toVersion: '2.0.0' }
    const savedAt = Date.now() - 61 * 60 * 1000
    saveHandoff({ requestId, taskId: 'old', context, savedAt }, 'panel')
    installTask.stillKnown.mockResolvedValueOnce(known)
    try {
      mount()
      await flush()
      expect(installTask.stillKnown).toHaveBeenCalledExactlyOnceWith('old')
      expect(installTask.release).toHaveBeenCalledExactlyOnceWith('panel')
      if (known) {
        expect(installTask.track).toHaveBeenCalledExactlyOnceWith('old', context, 'panel', true)
        expect(storedHandoff('panel')?.taskId).toBe('old')
      } else {
        expect(installTask.track).not.toHaveBeenCalled()
        expect(storedHandoff('panel')).toBeNull()
      }
    } finally {
      forgetHandoff(requestId, 'panel')
    }
  })

  it('rechecks a pending request after the previous page releases its slot', async () => {
    const requestId = 'b'.repeat(32)
    const context = { pluginId: '1', name: 'Demo', mode: 'install' as const, toVersion: '2.0.0' }
    const shared = reactive(installTask)
    saveHandoff({ requestId, context }, 'panel')
    try {
      shared.reservation = 'panel'
      mount()
      await flush()
      expect(installTask.track).not.toHaveBeenCalled()
      saveHandoff({ requestId, context, taskId: 'accepted' }, 'panel')
      installTask.track.mockResolvedValueOnce({ ok: true, aborted: false })
      shared.reservation = null
      await flush()
      expect(installTask.track).toHaveBeenCalledExactlyOnceWith('accepted', context, 'panel', true)
      expect(storedHandoff('panel')).toBeNull()
    } finally {
      shared.reservation = null
      forgetHandoff(requestId, 'panel')
    }
  })

  it('finds the pre-navigation request by ID without posting a second install', async () => {
    const requestId = 'a'.repeat(32)
    const context = { pluginId: '1', name: 'Demo', mode: 'install' as const, toVersion: '2.0.0' }
    saveHandoff({ requestId, context }, 'panel')
    try {
      vi.mocked(fetchBridge).mockImplementation(async path => path.includes('/by-request/')
        ? Response.json({ task_id: 'resumed' }) : response([installed]))
      installTask.track.mockResolvedValueOnce({ ok: true, aborted: false })
      mount()
      await flush()
      expect(installTask.track).toHaveBeenCalledWith('resumed', context, 'panel', true)
      expect(vi.mocked(fetchBridge).mock.calls.some(([path]) => path === '/market/install')).toBe(false)
      expect(storedHandoff('panel')).toBeNull()
    } finally {
      forgetHandoff(requestId, 'panel')
    }
  })

  it('is picked up again on its card once the market is read, holding the install slot until its outcome is told', async () => {
    const context = { pluginId: '1', name: 'Demo', mode: 'install', channel: 'stable', fromVersion: null, toVersion: '2.0.0' }
    installTask.stored.mockReturnValueOnce({ taskId: 'kept', context })
    const order: string[] = []
    installTask.reserve.mockImplementationOnce(() => { order.push('reserve'); return true })
    installTask.track.mockImplementationOnce(async () => { order.push('track'); return { ok: false, aborted: true } })
    installTask.release.mockImplementationOnce(() => { order.push('release') })
    mount()
    await flush()
    expect(installTask.track).toHaveBeenCalledWith('kept', context, 'panel', true)
    expect(order).toEqual(['reserve', 'track', 'release'])
  })

  it('is not picked up by a page that left while the catalog was still being read', async () => {
    installTask.stored.mockReturnValue({ taskId: 'kept', context: { pluginId: '1', name: 'Demo', mode: 'install' } })
    try {
      let answer!: (value: unknown) => void
      vi.mocked(fetchMarketCatalog).mockReturnValueOnce(new Promise((resolve) => { answer = resolve }) as never)
      mount()
      await flush()
      expect(installTask.reserve).not.toHaveBeenCalled()
      cleanup()
      answer([])
      await flush()
      expect(installTask.reserve).not.toHaveBeenCalled()
      expect(installTask.track).not.toHaveBeenCalled()
    } finally {
      installTask.stored.mockReturnValue(null)
    }
  })

  it('kept over an hour ago, is asked about first: picked up while the server still has it, left alone once it is gone', async () => {
    const context = { pluginId: '1', name: 'Demo', mode: 'install' }
    installTask.stored.mockReturnValue({ taskId: 'old', context, old: true })
    try {
      installTask.stillKnown.mockResolvedValueOnce(false)
      mount()
      await flush()
      expect(installTask.stillKnown).toHaveBeenCalledWith('old')
      expect(installTask.reserve).toHaveBeenCalledExactlyOnceWith('panel')
      expect(installTask.release).toHaveBeenCalledExactlyOnceWith('panel')
      expect(installTask.track).not.toHaveBeenCalled()
      cleanup()

      // The page left while the server was asked: the answer comes to nothing.
      let answer!: (known: boolean) => void
      installTask.stillKnown.mockReturnValueOnce(new Promise((resolve) => { answer = resolve }))
      mount()
      await flush()
      cleanup()
      answer(true)
      await flush()
      expect(installTask.release).toHaveBeenCalledTimes(2)
      expect(installTask.track).not.toHaveBeenCalled()

      installTask.stillKnown.mockResolvedValueOnce(true)
      mount()
      await flush()
      expect(installTask.track).toHaveBeenCalledWith('old', context, 'panel', true)
    } finally {
      installTask.stored.mockReturnValue(null)
    }
  })

  it('a recent one is picked up without asking first', async () => {
    const context = { pluginId: '1', name: 'Demo', mode: 'install' }
    installTask.stored.mockReturnValueOnce({ taskId: 'kept', context })
    mount()
    await flush()
    expect(installTask.stillKnown).not.toHaveBeenCalled()
    expect(installTask.track).toHaveBeenCalledWith('kept', context, 'panel', true)
  })

  it('is left for later when another install holds the slot', async () => {
    installTask.stored.mockReturnValueOnce({ taskId: 'kept', context: { pluginId: '1', name: 'Demo', mode: 'install' } })
    installTask.reserve.mockReturnValueOnce(false)
    mount()
    await flush()
    expect(installTask.track).not.toHaveBeenCalled()
  })

  it('is left alone when nothing was kept', async () => {
    mount()
    await flush()
    expect(installTask.track).not.toHaveBeenCalled()
  })
})

describe('market categories', () => {
  it('keeps the chosen category while a new sort loads, and drops it only when the new catalog lacks it', async () => {
    const catalog = (zones: string[]) => zones.map((zone, i) => ({ id: String(i), slug: `p-${i}`, name: `p-${i}`, zone, version: '1.0.0', has_release: true }))
    vi.mocked(fetchMarketCatalog).mockResolvedValue(catalog(['tool', 'game', 'tool']) as never)
    const ui = mount()
    await flush()
    ;(ui.root.querySelector('[data-category="zone:tool"]') as HTMLButtonElement).click()
    await flush()
    expect(ui.cardCount()).toBe(2)

    let resolve!: (value: unknown) => void
    vi.mocked(fetchMarketCatalog).mockReturnValueOnce(new Promise((r) => { resolve = r }) as never)
    const sort = ui.root.querySelector('[data-testid="market-sort"]') as HTMLSelectElement
    sort.value = 'name'
    sort.dispatchEvent(new Event('change'))
    await flush()
    // The list is emptied while the new order loads: the category stays chosen.
    expect(ui.root.querySelector('[data-testid="market-categories"]')?.getAttribute('data-value')).toBe('zone:tool')
    resolve(catalog(['tool', 'game']))
    await flush()
    expect(ui.root.querySelector('[data-testid="market-categories"]')?.getAttribute('data-value')).toBe('zone:tool')
    expect(ui.cardCount()).toBe(1)

    vi.mocked(fetchMarketCatalog).mockResolvedValueOnce(catalog(['game']) as never)
    sort.value = 'download_count'
    sort.dispatchEvent(new Event('change'))
    await flush()
    expect(ui.root.querySelector('[data-testid="market-categories"]')?.getAttribute('data-value')).toBe('all')
  })

  it('keeps the chosen category when a read fails, and drops it when the catalog read is empty', async () => {
    const catalog = (zones: string[]) => zones.map((zone, i) => ({ id: String(i), slug: `p-${i}`, name: `p-${i}`, zone, version: '1.0.0', has_release: true }))
    vi.mocked(fetchMarketCatalog).mockResolvedValue(catalog(['tool', 'game']) as never)
    const ui = mount()
    await flush()
    ;(ui.root.querySelector('[data-category="zone:tool"]') as HTMLButtonElement).click()
    await flush()
    const chosen = () => ui.root.querySelector('[data-testid="market-categories"]')?.getAttribute('data-value')
    const sort = ui.root.querySelector('[data-testid="market-sort"]') as HTMLSelectElement

    // A failed read empties the list too; the choice waits for the retry.
    vi.mocked(fetchMarketCatalog).mockResolvedValueOnce(null as never)
    sort.value = 'name'
    sort.dispatchEvent(new Event('change'))
    await flush()
    expect(ui.root.querySelector('[data-testid="market-load-failed"]')).not.toBeNull()
    expect(chosen()).toBe('zone:tool')

    // A catalog that was read and has nothing (a channel without plugins): no category to keep.
    vi.mocked(fetchMarketCatalog).mockResolvedValueOnce([] as never)
    sort.value = 'download_count'
    sort.dispatchEvent(new Event('change'))
    await flush()
    expect(chosen()).toBe('all')
  })
})

