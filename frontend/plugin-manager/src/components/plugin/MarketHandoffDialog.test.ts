// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, reactive, ref, watch } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import MarketHandoffDialog from './MarketHandoffDialog.vue'
import { fetchMarketPluginDetailed, fetchMarketPluginVersions, isMarketAvailable } from '@/api/market'
import { fetchBridge } from '@/api/marketBridge'
import { useMarketInstalledStore } from '@/stores/marketInstalled'
import type { MarketHandoffRequest } from '@/utils/marketHandoff'

const pluginState = reactive({
  registryRevision: 0,
  pluginSummariesWithStatus: [] as Array<{ id: string; slug?: string }>,
  fetchPluginSummaries: vi.fn(async () => undefined),
  syncRegistryAndFetchSummaries: vi.fn(async () => {
    pluginState.pluginSummariesWithStatus = [{ id: 'neko_pawpilot' }]
  }),
  fetchPluginStatus: vi.fn(async () => 'ok'),
})
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => pluginState }))
const preference = reactive({ channel: 'stable' })
vi.mock('@/stores/userPreference', () => ({
  useUserPreferenceStore: () => preference,
}))
vi.mock('@/composables/useGithubMirrorSource', () => ({
  useGithubMirrorSource: () => ({ ensureDownloadPreferences: vi.fn(async () => undefined) }),
}))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/i18n', () => ({ messageKeyReady: async (key: string) => key }))

const trackMock = vi.fn()
const taskStoreState = reactive({
  task: null as Record<string, unknown> | null,
  context: null as Record<string, unknown> | null,
  taskId: null as string | null,
  owner: null as string | null,
  reservation: null as string | null,
  cancelling: false,
  overtime: false,
  detailsExpanded: false,
  running: false,
  done: false,
  percent: 0,
  warnings: [] as string[],
  steps: [] as unknown[],
  stageLabelKey: 'market.installStage.pending',
  reserve: vi.fn((owner: string) => {
    taskStoreState.reservation = owner
    return true
  }),
  release: vi.fn((owner: string) => {
    if (taskStoreState.reservation === owner) taskStoreState.reservation = null
  }),
  track: trackMock,
  cancel: vi.fn(async () => 'ok'),
  dismiss: vi.fn(() => {
    taskStoreState.task = null
    taskStoreState.taskId = null
    taskStoreState.owner = null
    taskStoreState.done = false
  }),
})
vi.mock('@/stores/marketInstallTask', () => ({
  useMarketInstallTaskStore: () => taskStoreState,
}))
vi.mock('@/components/plugin/MarketInstallProgress.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      name: 'MarketInstallProgress',
      setup: () => () => h('div', { 'data-testid': 'progress-body' }),
    }),
  }
})
vi.mock('@/api/market', () => ({
  fetchMarketPluginDetailed: vi.fn(),
  fetchMarketPluginVersions: vi.fn(),
  isMarketAvailable: vi.fn(),
}))
vi.mock('@/api/marketBridge', async importOriginal => ({
  ...await importOriginal<typeof import('@/api/marketBridge')>(),
  fetchBridge: vi.fn(),
  ensureBridgeToken: vi.fn(async () => 'token'),
}))

vi.mock('@/utils/confirmBuiltinOverride', () => ({ confirmBuiltinOverride: async () => true }))

let cleanup = () => {}

async function flush() {
  for (let i = 0; i < 20; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

function mountDialog(handoffRequest: MarketHandoffRequest | null, closeDelay = 0) {
  const handoff = ref<MarketHandoffRequest | null>(handoffRequest)
  const finished = vi.fn()
  const root = document.createElement('div')
  document.body.append(root)

  const app = createApp(defineComponent({
    setup: () => () => h(MarketHandoffDialog, {
      handoff: handoff.value,
      onFinished: finished,
    }),
  }))
  const pinia = createPinia()
  setActivePinia(pinia)
  app.use(pinia)
  app.config.warnHandler = () => {}
  app.component('ElDialog', defineComponent({
    props: ['modelValue', 'title'],
    emits: ['update:modelValue', 'open', 'closed'],
    setup(props, { slots, emit }) {
      watch(() => props.modelValue, (now, prev) => {
        if (now) emit('open')
        if (prev && !now) {
          if (closeDelay) setTimeout(() => emit('closed'), closeDelay)
          else emit('closed')
        }
      })
      return () => {
        if (!props.modelValue) return null
        return h('div', { 'data-dialog': props.title }, [
          slots.default?.(),
          slots.footer?.(),
        ])
      }
    },
  }))
  app.component('ElButton', defineComponent({
    props: ['disabled', 'type'],
    emits: ['click'],
    setup(props, { slots, emit }) {
      return () => h('button', {
        disabled: props.disabled,
        'data-btn-type': props.type,
        onClick: () => emit('click'),
      }, slots.default?.())
    },
  }))
  app.component('ElTag', defineComponent({
    setup(_props, { slots }) {
      return () => h('span', { class: 'el-tag' }, slots.default?.())
    },
  }))
  app.component('ElAlert', defineComponent({
    props: ['type', 'title'],
    setup(props) {
      return () => h('div', { 'data-alert-type': props.type }, props.title)
    },
  }))
  app.component('ElIcon', { render() { return null } })
  app.mount(root)
  cleanup = () => {
    app.unmount()
    root.remove()
  }
  return { root, handoff, finished }
}

const samplePlugin = {
  id: 58,
  rawId: 58,
  slug: 'neko_pawpilot',
  name: '猫爪副驾',
  description: 'desc',
  version: '0.0.1',
  author: { name: 'author' },
  download_url: 'https://github.com/owner/repo/releases/download/v0.0.1/pkg.neko-plugin',
  tags: [],
  downloads: 1,
  likes: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  latest_channel: 'stable',
  latest_package_sha256: 'a'.repeat(64),
  latest_payload_hash: null,
  latest_published_at: '2026-01-01T00:00:00Z',
  has_release: true,
}

describe('MarketHandoffDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    preference.channel = 'stable'
    localStorage.clear()
    sessionStorage.clear()
    vi.useFakeTimers()
    pluginState.pluginSummariesWithStatus = []
    taskStoreState.task = null
    taskStoreState.context = null
    taskStoreState.taskId = null
    taskStoreState.owner = null
    taskStoreState.reservation = null
    taskStoreState.detailsExpanded = false
    taskStoreState.running = false
    taskStoreState.done = false

    vi.mocked(isMarketAvailable).mockResolvedValue(true)
    vi.mocked(fetchMarketPluginDetailed).mockResolvedValue({
      plugin: samplePlugin,
      notFound: false,
    })
    vi.mocked(fetchMarketPluginVersions).mockResolvedValue([
      {
        id: 1,
        plugin_id: 58,
        version: '0.0.1',
        channel: 'stable',
        package_url: 'https://github.com/owner/repo/releases/download/v0.0.1/pkg.neko-plugin',
        package_sha256: 'a'.repeat(64),
        payload_hash: null,
        is_latest: true,
        yanked_at: null,
        yanked_reason: null,
        created_at: '2026-01-01T00:00:00Z',
      },
    ])
    vi.mocked(fetchBridge).mockImplementation(async (path: string) => {
      if (path === '/market/installed') {
        return new Response(JSON.stringify({ installed: [] }), { status: 200 })
      }
      if (path === '/market/install') {
        return new Response(JSON.stringify({ task_id: 'task-58' }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 404 })
    })
    trackMock.mockImplementation(async (_id: string, _ctx: unknown, owner: string) => {
      taskStoreState.owner = owner
      taskStoreState.task = {
        task_id: 'task-58',
        status: 'completed',
        stage: 'completed',
        result: {
          install: { plugin_id: 'neko_pawpilot' },
          rollback_status: 'not_needed',
        },
      }
      taskStoreState.done = true
      return { ok: true }
    })
  })

  afterEach(() => {
    cleanup()
    cleanup = () => {}
    vi.useRealTimers()
  })

  const request = { pluginId: '58', version: '0.0.1', nonce: 1 }
  const primary = (root: HTMLElement) => root.querySelector<HTMLButtonElement>('button[data-btn-type="primary"]')!

  it('keeps versioned desktop links on stable even when the user prefers beta', async () => {
    preference.channel = 'beta'
    const { root } = mountDialog(request)
    await flush()
    expect(fetchMarketPluginVersions).toHaveBeenCalledWith('58', { channel: 'stable', version: '0.0.1' })
    expect(root.textContent).toContain('plugins.installSource.channelLabels.stable')
    expect(preference.channel).toBe('beta')
  })

  it('uses the selected beta channel for an unversioned link and posts only after consent', async () => {
    preference.channel = 'beta'
    vi.mocked(fetchMarketPluginVersions).mockResolvedValueOnce([{
      id: 2, plugin_id: 58, version: '0.1.0-beta', channel: 'beta',
      package_url: 'https://github.com/owner/repo/releases/download/beta/pkg.neko-plugin',
      package_sha256: 'b'.repeat(64), payload_hash: null, is_latest: true,
      yanked_at: null, yanked_reason: null, created_at: '2026-01-02T00:00:00Z',
    }])
    const { root } = mountDialog({ ...request, version: '' })
    await flush()
    expect(fetchMarketPluginVersions).toHaveBeenCalledWith('58', { channel: 'beta', version: '' })
    expect(root.textContent).toContain('0.1.0-beta')
    expect(root.textContent).toContain('plugins.installSource.channelLabels.beta')
    expect(root.textContent).toContain('plugins.installSource.channel.market')
    const submissions = () => vi.mocked(fetchBridge).mock.calls.filter(([url]) => url === '/market/install')
    expect(submissions()).toHaveLength(0)
    primary(root).click()
    await flush()
    expect(submissions()).toHaveLength(1)
    expect(JSON.parse(String(submissions()[0]?.[1]?.body))).toMatchObject({
      channel: 'beta', version: '0.1.0-beta', package_sha256: 'b'.repeat(64),
    })
  })

  it.each(['local', 'server'])('keeps an unversioned Beta selection during %s plan changes', async source => {
    preference.channel = 'beta'
    vi.mocked(fetchMarketPluginVersions).mockResolvedValue([{
      id: 2, plugin_id: 58, version: '0.1.0-beta', channel: 'beta',
      package_url: 'https://github.com/owner/repo/releases/download/beta/pkg.neko-plugin',
      package_sha256: 'b'.repeat(64), payload_hash: null, is_latest: true,
      yanked_at: null, yanked_reason: null, created_at: '2026-01-02T00:00:00Z',
    }])
    const { root } = mountDialog({ ...request, version: '' })
    await flush()
    preference.channel = 'stable'
    vi.mocked(fetchBridge).mockImplementation(async url => url === '/market/install'
      ? Response.json({ detail: { code: 'plugin_upgrade_plan_changed' } }, { status: 409 })
      : Response.json({ installed: [{
        plugin_id: 'neko_pawpilot', effective_version: '2.0.0', effective_source: 'market',
        latest_install_source: { plugin_market_id: '58', version: '2.0.0', channel: 'stable' },
      }] }))
    if (source === 'local') await useMarketInstalledStore().ensureFresh({ force: true })
    primary(root).click()
    await flush()
    expect(fetchMarketPluginVersions).toHaveBeenLastCalledWith('58', { channel: 'beta', version: '0.1.0-beta' })
    expect(root.textContent).toContain('0.1.0-beta')
    expect(vi.mocked(fetchBridge).mock.calls.filter(([url]) => url === '/market/install'))
      .toHaveLength(source === 'local' ? 0 : 1)
  })

  it('requests the exact handoff release even when the current page contains newer versions', async () => {
    vi.mocked(fetchMarketPluginDetailed).mockResolvedValue({
      plugin: { ...samplePlugin, version: '0.0.51' },
      notFound: false,
    })
    const { root } = mountDialog(request)
    await flush()
    expect(fetchMarketPluginVersions).toHaveBeenCalledWith('58', { channel: 'stable', version: '0.0.1' })
    expect(root.textContent).toContain('0.0.1')
  })

  it('falls back to the plugin initial after an icon failure and retries on the next handoff', async () => {
    vi.mocked(fetchMarketPluginDetailed).mockResolvedValue({
      plugin: { ...samplePlugin, name: 'Demo', icon_url: 'data:image/png;base64,AA==' },
      notFound: false,
    })
    const { root, handoff } = mountDialog(request)
    await flush()
    const image = () => root.querySelector('.market-handoff-dialog__icon')
    image()!.dispatchEvent(new Event('error'))
    await flush()
    expect(image()).toBeNull()
    expect(root.querySelector('.market-handoff-dialog__monogram')?.textContent).toBe('D')
    expect(primary(root).textContent).toBe('market.handoff.confirmInstall')
    handoff.value = { ...request }
    await flush()
    expect(image()).toBeNull()
    expect(fetchMarketPluginDetailed).toHaveBeenCalledTimes(1)
    root.querySelector('button')!.click()
    await flush()
    handoff.value = { ...request, nonce: 2 }
    await flush()
    expect(image()).not.toBeNull()
    expect(trackMock).not.toHaveBeenCalled()
  })

  it.each(['installed', 'malformed', 'versions'])('blocks installation until %s lookup succeeds', async (fault) => {
    if (fault === 'installed') vi.mocked(fetchBridge).mockResolvedValueOnce(new Response('', { status: 503 }))
    else if (fault === 'malformed') vi.mocked(fetchBridge).mockResolvedValueOnce(Response.json({ items: [] }))
    else vi.mocked(fetchMarketPluginVersions).mockResolvedValueOnce(null)
    const { root } = mountDialog(request)
    await flush()
    expect(root.textContent).toContain(fault !== 'versions'
      ? 'market.handoff.installedLookupFailed' : 'market.handoff.versionLookupFailed')
    expect(root.textContent).not.toContain('market.handoff.useLatestVersion')
    expect(primary(root).textContent).toBe('market.retry')
    primary(root).click()
    await flush()
    expect(primary(root).textContent).toBe('market.handoff.confirmInstall')
    expect(root.textContent).toContain('0.0.1')
    expect(trackMock).not.toHaveBeenCalled()
  })

  it('uses the new projection if the Installed tab finishes its initial sync during lookup', async () => {
    vi.mocked(fetchBridge).mockImplementationOnce(async () => {
      pluginState.registryRevision++
      return Response.json({ installed: [] })
    })
    const { root } = mountDialog(request)
    await flush()
    expect(vi.mocked(fetchBridge).mock.calls.filter(([url]) => url === '/market/installed')).toHaveLength(2)
    expect(primary(root).textContent).toBe('market.handoff.confirmInstall')
    expect(trackMock).not.toHaveBeenCalled()
  })

  it.each([
    ['0.0.0', 'upgrade', 'confirmUpgrade'],
    ['0.0.1', 'reinstall', 'confirmReinstall'],
  ])('binds the installed TOML id and recorded version %s for %s despite different repository and manifest values', async (version, mode, label) => {
    vi.mocked(fetchMarketPluginDetailed).mockResolvedValueOnce({
      plugin: { ...samplePlugin, slug: 'paw-pilot', github_repo: 'owner/paw-pilot' },
      notFound: false,
    })
    vi.mocked(fetchBridge).mockImplementation(async path => path === '/market/installed'
      ? Response.json({ installed: [{
        plugin_id: 'neko_pawpilot', effective_source: 'market', effective_version: '3.0.0',
        latest_install_source: { plugin_market_id: '58', version, channel: 'stable' },
      }] })
      : Response.json({ task_id: 'task-58' }))
    const { root } = mountDialog(request)
    await flush()
    expect(primary(root).textContent).toBe(`market.handoff.${label}`)
    primary(root).click()
    await flush()
    const post = vi.mocked(fetchBridge).mock.calls.find(([url]) => url === '/market/install')
    expect(JSON.parse(String(post?.[1]?.body))).toMatchObject({
      expected_plugin_toml_id: 'neko_pawpilot', expected_current_version: version, mode, version: '0.0.1',
    })
  })

  it('explains a missing recorded version without offering a replacement', async () => {
    vi.mocked(fetchBridge).mockImplementation(async () => Response.json({ installed: [{
      plugin_id: 'neko_pawpilot', effective_source: 'market', effective_version: '3.0.0',
      latest_install_source: { plugin_market_id: '58', version: '  ', channel: 'stable' },
    }] }))
    const { root } = mountDialog(request)
    await flush()
    expect(root.textContent).toContain('market.missingInstalledVersion')
    expect(root.textContent).not.toContain('market.handoff.confirmDowngrade')
    expect(vi.mocked(fetchBridge).mock.calls.some(([url]) => url === '/market/install')).toBe(false)
  })

  it('requires renewed consent after another install changes the visible plan', async () => {
    const { root } = mountDialog(request)
    await flush()
    const current = () => Response.json({ installed: [{
      plugin_id: 'neko_pawpilot', effective_version: '2.0.0', effective_source: 'market',
      latest_install_source: { plugin_market_id: '58', version: '2.0.0', channel: 'stable' },
    }] })
    vi.mocked(fetchBridge).mockImplementation(async () => current())
    await useMarketInstalledStore().ensureFresh({ force: true })
    primary(root).click()
    await flush()
    expect(primary(root).textContent).toContain('market.handoff.confirmDowngrade')
    expect(vi.mocked(fetchBridge).mock.calls.some(([url]) => url === '/market/install')).toBe(false)
  })

  it('releases the queue if progress finishes before the confirmation finishes closing', async () => {
    const { root, finished } = mountDialog(request, 1200)
    await flush()
    primary(root).click()
    await flush()
    await vi.advanceTimersByTimeAsync(700)
    expect(finished).not.toHaveBeenCalled()
    expect(root.querySelector('[data-testid="progress-body"]')).toBeNull()
    await vi.advanceTimersByTimeAsync(500)
    await flush()
    expect(finished).toHaveBeenCalledExactlyOnceWith(request.nonce)
  })

  it('refreshes the installed list and closes progress after a successful handoff', async () => {
    const { root } = mountDialog({ pluginId: '58', version: '0.0.1', nonce: 1 })
    await flush()

    const confirmBtn = root.querySelector('button[data-btn-type="primary"]') as HTMLButtonElement | null
    expect(confirmBtn).not.toBeNull()
    confirmBtn!.click()
    await flush()

    expect(trackMock).toHaveBeenCalledWith('task-58', expect.objectContaining({
      pluginId: '58',
      mode: 'install',
    }), 'handoff')

    expect(root.querySelector('[data-testid="progress-body"]')).not.toBeNull()
    await vi.advanceTimersByTimeAsync(700)
    await flush()

    expect(pluginState.syncRegistryAndFetchSummaries).toHaveBeenCalled()
    expect(root.querySelector('[data-testid="progress-body"]')).toBeNull()
  })

  it('cancels auto-close when user expands install step details', async () => {
    const { root } = mountDialog({ pluginId: '58', version: '0.0.1', nonce: 1 })
    await flush()

    taskStoreState.detailsExpanded = true
    const confirmBtn = root.querySelector('button[data-btn-type="primary"]') as HTMLButtonElement
    confirmBtn.click()
    await flush()

    await vi.advanceTimersByTimeAsync(1000)
    await flush()

    expect(root.querySelector('[data-testid="progress-body"]')).not.toBeNull()
  })

  it('keeps the local builtin ID when confirming a desktop override', async () => {
    vi.mocked(fetchBridge).mockImplementation(async path => path === '/market/installed'
      ? Response.json({ installed: [{
        plugin_id: 'real_builtin', effective_source: 'builtin', effective_version: '0.0.0',
        latest_install_source: { plugin_market_id: '58', version: '0.0.0', channel: 'stable' },
      }] })
      : Response.json({ confirmation_token: 'confirmed', task_id: 'override' }))
    const { root } = mountDialog(request)
    await flush()
    primary(root).click()
    await flush()
    const posts = vi.mocked(fetchBridge).mock.calls.filter(([, init]) => init?.method === 'POST')
    expect(posts.map(([url]) => url)).toEqual(['/market/override-confirmation', '/market/install'])
    for (const [, init] of posts) {
      const body = JSON.parse(String(init?.body))
      expect(body).toMatchObject({ mode: 'override_builtin', expected_plugin_toml_id: 'real_builtin' })
      expect(body).not.toHaveProperty('expected_current_version')
    }
  })

  it('warns on manual downgrade and uses downgrade label', async () => {
    vi.mocked(fetchBridge).mockImplementation(async (path: string) => {
      if (path === '/market/installed') {
        return new Response(JSON.stringify({
          installed: [{
            plugin_id: 'neko_pawpilot',
            effective_source: 'manual',
            effective_version: '0.1.3',
            market_installed: false,
            latest_install_source: {
              plugin_market_id: '58',
              channel: 'stable',
              version: '0.1.3',
              package_sha256: 'b'.repeat(64),
              payload_hash: null,
              package_url: 'https://example/pkg.zip',
              published_at: '2026-01-01T00:00:00Z',
            },
          }],
        }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 404 })
    })

    const { root } = mountDialog({ pluginId: '58', version: '0.0.1', nonce: 1 })
    await flush()

    const alert = root.querySelector('[data-alert-type="warning"]')
    expect(alert?.textContent).toBe('market.handoff.manualDowngradeHint')
    const confirmBtn = root.querySelector('button[data-btn-type="primary"]')
    expect(confirmBtn?.textContent?.trim()).toBe('market.handoff.confirmDowngrade')
  })

  it('shows 404 not-found state with unavailable title and close button, and never substitutes the latest version', async () => {
    vi.mocked(fetchMarketPluginDetailed).mockResolvedValueOnce({ plugin: null, notFound: true })
    const ui1 = mountDialog({ pluginId: '999999', version: '0.0.1', nonce: 1 })
    await flush()
    expect(ui1.root.querySelector('[data-dialog]')?.getAttribute('data-dialog')).toBe('market.handoff.unavailableTitle')
    expect(ui1.root.querySelector('[data-alert-type="error"]')?.textContent).toBe('market.handoff.pluginNotFound')
    expect(ui1.root.querySelector('button')?.textContent?.trim()).toBe('common.close')
    cleanup()

    vi.mocked(fetchMarketPluginDetailed).mockResolvedValueOnce({ plugin: samplePlugin, notFound: false })
    const ui2 = mountDialog({ pluginId: '58', version: '9.9.9', nonce: 2 })
    await flush()
    expect(ui2.root.querySelector('[data-alert-type="error"]')?.textContent).toBe('market.handoff.versionUnavailable')
    expect(primary(ui2.root)).toBeNull()
  })
})
