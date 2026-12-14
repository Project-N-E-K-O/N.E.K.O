// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import RuntimeScheduler from './RuntimeScheduler.vue'
import DeveloperAdvisoryList from '@/components/runtime/DeveloperAdvisoryList.vue'
import { pluginState } from '@/components/plugin/console/pluginState'
import { inUse } from '@/components/plugin/console/usePluginUseSwitch'
import { runtimeSchedulerMessages } from '@/i18n/runtime-scheduler/words'
import type { RuntimeAdvisoriesResponse, RuntimeOverviewResponse } from '@/api/runtimeScheduler'

const api = vi.hoisted(() => ({
  getRuntimeOverview: vi.fn(),
  getRuntimeAdvisories: vi.fn(),
  applyRuntimeAdvisory: vi.fn(),
  dismissRuntimeAdvisory: vi.fn(),
  undismissRuntimeAdvisory: vi.fn(),
  createRuntimePool: vi.fn(),
  deleteRuntimePool: vi.fn(),
  setPluginRuntimeAssignment: vi.fn(),
  clearPluginDemotion: vi.fn(),
  updateRuntimeSettings: vi.fn(),
  updateFaultReporting: vi.fn(),
  push: vi.fn(),
  replace: vi.fn(),
}))

const routeState = reactive({
  name: 'RuntimeScheduler',
  path: '/plugins/_runtime',
  query: {} as Record<string, string>,
})

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: api.push, replace: api.replace }),
}))

vi.mock('@/api/runtimeScheduler', () => ({
  getRuntimeOverview: api.getRuntimeOverview,
  getRuntimeAdvisories: api.getRuntimeAdvisories,
  applyRuntimeAdvisory: api.applyRuntimeAdvisory,
  dismissRuntimeAdvisory: api.dismissRuntimeAdvisory,
  undismissRuntimeAdvisory: api.undismissRuntimeAdvisory,
  createRuntimePool: api.createRuntimePool,
  deleteRuntimePool: api.deleteRuntimePool,
  setPluginRuntimeAssignment: api.setPluginRuntimeAssignment,
  clearPluginDemotion: api.clearPluginDemotion,
  updateRuntimeSettings: api.updateRuntimeSettings,
  updateFaultReporting: api.updateFaultReporting,
}))

const uiMocks = vi.hoisted(() => ({
  messageSuccess: vi.fn(),
  messageWarning: vi.fn(),
  messageError: vi.fn(),
  confirm: vi.fn(async () => 'confirm'),
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    success: uiMocks.messageSuccess,
    warning: uiMocks.messageWarning,
    error: uiMocks.messageError,
  },
  ElMessageBox: { confirm: uiMocks.confirm },
}))

function sampleOverview(): RuntimeOverviewResponse {
  return {
    shared_host_enabled: true,
    policy_shared_host_enabled: true,
    min_market_reputation_score: 60,
    marketplace_fault_reporting_enabled: false,
    global: {
      process_count: 2,
      shared_process_count: 1,
      total_memory_mb: 140,
      total_memory_uss_mb: 112.5,
      total_threads: 14,
      running_plugins: 3,
    },
    processes: [
      {
        pid: 4001,
        pool_id: 'builtin_shared',
        isolation_mode: 'shared',
        plugin_ids: ['memo_reminder'],
        plugin_count: 1,
        cpu_percent: 0.4,
        memory_mb: 72,
        memory_uss_mb: 58.2,
        memory_percent: 0.4,
        num_threads: 8,
        pending_requests: 0,
      },
      {
        pid: 4002,
        pool_id: null,
        isolation_mode: 'dedicated',
        plugin_ids: ['idle_ded'],
        plugin_count: 1,
        cpu_percent: 0.1,
        memory_mb: 68,
        memory_uss_mb: 54.3,
        memory_percent: 0.3,
        num_threads: 6,
        pending_requests: 0,
      },
    ],
    pools: [
      {
        pool_id: 'builtin_shared',
        builtin: true,
        max_plugins: 16,
        watchdog_sensitivity: 'standard',
        auto_demote: true,
        description: 'Built-in shared pool',
        alive: true,
        pid: 4001,
        plugin_ids: ['memo_reminder'],
        plugin_count: 1,
        event_loop_lag_ms_p95: 8.5,
        metrics: {
          pid: 4001,
          pool_id: 'builtin_shared',
          isolation_mode: 'shared',
          plugin_ids: ['memo_reminder'],
          plugin_count: 1,
          cpu_percent: 0.4,
          memory_mb: 72,
          memory_uss_mb: 58.2,
          memory_percent: 0.4,
          num_threads: 8,
          pending_requests: 0,
        },
      },
      {
        pool_id: 'im_bridges',
        builtin: false,
        max_plugins: 8,
        watchdog_sensitivity: 'strict',
        auto_demote: true,
        description: 'Chat bridges',
        alive: false,
        pid: null,
        plugin_ids: [],
        plugin_count: 0,
        event_loop_lag_ms_p95: 0,
        metrics: null,
      },
    ],
    standby_pool: {
      enabled: true,
      max_size: 1,
      ready_count: 1,
      ready_pids: [5001],
      warming_count: 0,
      spawned_total: 4,
      claimed_total: 3,
      fallback_total: 0,
      closed: false,
    },
    plugins: [
      {
        plugin_id: 'idle_ded',
        name: 'Idle Dedicated',
        version: '1.0.0',
        placement: null,
        eligibility: {
          plugin_id: 'idle_ded',
          plugin_version: '1.0.0',
          install_channel: 'market',
          manifest_isolation: 'auto',
          technically_eligible: true,
          auto_shared_eligible: true,
          hard_blocked_reasons: [],
          trust_blocked_reasons: [],
          findings: [],
          default_pool_id: 'builtin_shared',
        },
        running: true,
        running_isolation_mode: 'dedicated',
        running_pool_id: null,
        startup_ms: 420,
        user_override: null,
        watchdog_profile: { event_loop_lag_ms_p95: 4, blocking_events_count: 0, spawned_threads: 0 },
        lazy_activation: {
          activation_mode: 'always',
          idle_freeze_seconds: null,
          standby: false,
          standby_blocked_reasons: [],
          manually_stopped: false,
          idle_seconds: 2100,
        },
      },
      {
        plugin_id: 'web_search',
        name: 'Web Search',
        version: '0.1.6',
        placement: null,
        eligibility: {
          plugin_id: 'web_search',
          plugin_version: '0.1.6',
          install_channel: 'builtin',
          manifest_isolation: 'auto',
          technically_eligible: true,
          auto_shared_eligible: true,
          hard_blocked_reasons: [],
          trust_blocked_reasons: [],
          findings: [],
          default_pool_id: 'builtin_shared',
        },
        running: false,
        running_isolation_mode: null,
        running_pool_id: null,
        startup_ms: null,
        user_override: null,
        watchdog_profile: null,
        lazy_activation: {
          activation_mode: 'on_demand',
          idle_freeze_seconds: 300,
          standby: true,
          standby_blocked_reasons: [],
          manually_stopped: false,
          idle_seconds: null,
        },
      },
      {
        plugin_id: 'native_tool',
        name: 'Native Tool',
        version: '1.0.0',
        placement: null,
        eligibility: {
          plugin_id: 'native_tool',
          plugin_version: '1.0.0',
          install_channel: 'manual',
          manifest_isolation: 'auto',
          technically_eligible: false,
          auto_shared_eligible: false,
          hard_blocked_reasons: ['native_loader'],
          trust_blocked_reasons: [],
          findings: [{ code: 'native_loader', file: '__init__.py', line: 3, symbol: 'ctypes' }],
          default_pool_id: null,
        },
        running: false,
        running_isolation_mode: null,
        running_pool_id: null,
        startup_ms: null,
        user_override: null,
        watchdog_profile: null,
        lazy_activation: {
          activation_mode: 'always',
          idle_freeze_seconds: null,
          standby: false,
          standby_blocked_reasons: [],
          manually_stopped: false,
          idle_seconds: null,
        },
      },
    ],
    watchdog_demotions: {
      native_tool: {
        plugin_id: 'native_tool',
        plugin_version: '1.0.0',
        reason_code: 'event_loop_blocking_demotion',
      },
    },
    fault_events_count: 1,
  }
}

function sampleAdvisories(): RuntimeAdvisoriesResponse {
  return {
    advisories: [
      {
        id: 'user:USER_CONSOLIDATE_TO_SHARED:idle_ded',
        audience: 'user',
        code: 'USER_CONSOLIDATE_TO_SHARED',
        severity: 'action',
        plugin_id: 'idle_ded',
        pool_id: 'builtin_shared',
        params: { plugin_id: 'idle_ded', plugin_name: 'Idle Dedicated', pool_id: 'builtin_shared', mb: 39.1 },
        estimated_savings_mb: 39.1,
        evidence: {},
        actions: [{ action_id: 'assign_shared', kind: 'apply', payload: { plugin_id: 'idle_ded', pool_id: 'builtin_shared' } }],
        dismissible: true,
        dismissed: false,
        dismissed_at: null,
      },
      {
        id: 'dev:DEV_CANDIDATE_ON_DEMAND:idle_ded',
        audience: 'developer',
        code: 'DEV_CANDIDATE_ON_DEMAND',
        severity: 'info',
        plugin_id: 'idle_ded',
        pool_id: null,
        params: { plugin_id: 'idle_ded', estimated_savings_mb: 60 },
        estimated_savings_mb: 60,
        evidence: { toml_snippet: '[plugin_runtime]\nactivation = "on_demand"\nidle_freeze_seconds = 300' },
        actions: [{ action_id: 'copy_toml_snippet', kind: 'copy', payload: { text: '[plugin_runtime]\nactivation = "on_demand"' } }],
        dismissible: true,
        dismissed: false,
        dismissed_at: null,
      },
    ],
    summary: {
      total: 2,
      active: 2,
      dismissed: 0,
      user_active: 1,
      developer_active: 1,
      estimated_savings_mb: 39.1,
    },
  }
}

function installStubs(app: ReturnType<typeof createApp>) {
  app.component('ElButton', defineComponent({
    props: { disabled: Boolean, loading: Boolean, type: String, size: String, plain: Boolean, text: Boolean },
    setup: (props, { slots, attrs }) => () => h('button', {
      ...attrs,
      disabled: props.disabled,
      'data-loading': props.loading ? 'true' : 'false',
    }, slots.default?.()),
  }))
  app.component('ElSwitch', defineComponent({
    props: { modelValue: Boolean, disabled: Boolean, loading: Boolean },
    emits: ['update:modelValue'],
    setup: (props, { attrs, emit }) => () => h('button', {
      ...attrs,
      role: 'switch',
      'aria-checked': String(props.modelValue),
      disabled: props.disabled,
      onClick: () => emit('update:modelValue', !props.modelValue),
    }),
  }))
  app.component('ElSelect', defineComponent({
    props: { modelValue: String, disabled: Boolean },
    emits: ['update:modelValue'],
    setup: (props, { attrs, emit, slots }) => () => h('select', {
      ...attrs,
      value: props.modelValue,
      disabled: props.disabled,
      onChange: (event: Event) => emit('update:modelValue', (event.target as HTMLSelectElement).value),
    }, slots.default?.()),
  }))
  app.component('ElOption', defineComponent({
    props: { value: String, label: String, disabled: Boolean },
    setup: (props) => () => h('option', { value: props.value, disabled: props.disabled }, props.label),
  }))
  app.component('ElInput', defineComponent({
    props: { modelValue: String },
    emits: ['update:modelValue'],
    setup: (props, { attrs, emit }) => () => h('input', {
      ...attrs,
      value: props.modelValue,
      onInput: (event: Event) => emit('update:modelValue', (event.target as HTMLInputElement).value),
    }),
  }))
  app.component('ElInputNumber', defineComponent({
    props: { modelValue: Number },
    emits: ['update:modelValue'],
    setup: (props, { attrs, emit }) => () => h('input', {
      ...attrs,
      type: 'number',
      value: props.modelValue,
      onInput: (event: Event) => emit('update:modelValue', Number((event.target as HTMLInputElement).value)),
    }),
  }))
  app.component('ElDialog', defineComponent({
    props: { modelValue: Boolean, title: String },
    emits: ['update:modelValue'],
    setup: (props, { slots, attrs }) => () => (props.modelValue
      ? h('div', { ...attrs, role: 'dialog' }, [slots.default?.(), slots.footer?.()])
      : null),
  }))
  app.component('RouterLink', defineComponent({
    props: ['to'],
    setup: (props, { slots, attrs }) => () => h('a', {
      ...attrs,
      href: typeof props.to === 'string' ? props.to : JSON.stringify(props.to),
    }, slots.default?.()),
  }))
}

async function flush() {
  for (let i = 0; i < 12; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

let cleanup = () => {}
afterEach(() => {
  cleanup()
  cleanup = () => {}
})

beforeEach(() => {
  vi.clearAllMocks()
  uiMocks.confirm.mockResolvedValue('confirm')
  routeState.name = 'RuntimeScheduler'
  routeState.query = {}
  api.getRuntimeOverview.mockResolvedValue(sampleOverview())
  api.getRuntimeAdvisories.mockResolvedValue(sampleAdvisories())
  api.applyRuntimeAdvisory.mockResolvedValue({ success: true })
  api.dismissRuntimeAdvisory.mockResolvedValue({ success: true })
  api.undismissRuntimeAdvisory.mockResolvedValue({ success: true })
  api.createRuntimePool.mockResolvedValue({ success: true })
  api.deleteRuntimePool.mockResolvedValue({ success: true })
  api.setPluginRuntimeAssignment.mockResolvedValue({ success: true })
  api.clearPluginDemotion.mockResolvedValue({ success: true })
  api.updateRuntimeSettings.mockResolvedValue({ success: true })
  api.updateFaultReporting.mockResolvedValue({ success: true })
})

async function mountPage(locale = 'en-US') {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(RuntimeScheduler)
  app.use(createI18n({ legacy: false, locale, fallbackLocale: 'en-US', messages: { 'en-US': {}, 'zh-CN': {} } }))
  installStubs(app)
  app.mount(root)
  cleanup = () => {
    app.unmount()
    root.remove()
  }
  await flush()
  return root
}

function keyPaths(value: unknown, prefix = ''): string[] {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return [prefix]
  return Object.entries(value as Record<string, unknown>).flatMap(([key, child]) =>
    keyPaths(child, prefix ? `${prefix}.${key}` : key),
  )
}

describe('RuntimeScheduler view', () => {
  it('renders user KPIs, advisories, pools, standby strip, and executes apply/dismiss', async () => {
    const root = await mountPage('en-US')
    expect(root.querySelector('[data-testid="runtime-kpis"]')?.textContent).toContain('112.5 MB')
    expect(root.querySelector('[data-testid="standby-plugins-list"]')?.textContent).toContain('Web Search')
    expect(root.querySelector('[data-testid="section-pools"]')?.textContent).toContain('1 warm shell ready')
    expect(root.querySelector('[data-testid="section-pools"]')?.textContent).toContain('3 fast wakes')
    expect(root.querySelectorAll('[data-testid="pool-row"]').length).toBe(2)

    // ARIA tabpanel association and keyboard arrow navigation.
    const userTab = root.querySelector<HTMLButtonElement>('#rt-tab-user')!
    const devTab = root.querySelector<HTMLButtonElement>('#rt-tab-developer')!
    expect(userTab.getAttribute('aria-controls')).toBe('rt-panel-user')
    expect(root.querySelector('#rt-panel-user')?.getAttribute('role')).toBe('tabpanel')
    userTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    expect(root.querySelector('#rt-panel-developer')?.getAttribute('role')).toBe('tabpanel')
    expect(devTab.getAttribute('aria-selected')).toBe('true')
    devTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }))
    await flush()
    expect(root.querySelector('#rt-panel-user')).not.toBeNull()

    const applyBtn = root.querySelector<HTMLButtonElement>('[data-action="assign_shared"]')!
    applyBtn.click()
    await flush()
    expect(api.applyRuntimeAdvisory).toHaveBeenCalledWith(
      'user:USER_CONSOLIDATE_TO_SHARED:idle_ded',
      'assign_shared',
    )

    const dismissBtn = root.querySelector<HTMLButtonElement>('[data-testid="user-advisory-dismiss"]')!
    dismissBtn.click()
    await flush()
    expect(api.dismissRuntimeAdvisory).toHaveBeenCalledWith('user:USER_CONSOLIDATE_TO_SHARED:idle_ded')
  })

  it('supports creating/deleting custom pools, saving assignments, and switching to developer view', async () => {
    const root = await mountPage('zh-CN')

    // Open create pool dialog and submit.
    root.querySelector<HTMLButtonElement>('[data-testid="open-create-pool"]')!.click()
    await flush()
    const idInput = root.querySelector<HTMLInputElement>('[data-testid="pool-id-input"]')!
    idInput.value = 'chat_pool'
    idInput.dispatchEvent(new Event('input'))
    await flush()
    root.querySelector<HTMLButtonElement>('[data-testid="submit-create-pool"]')!.click()
    await flush()
    expect(api.createRuntimePool).toHaveBeenCalledWith(
      expect.objectContaining({ pool_id: 'chat_pool' }),
    )

    // Delete custom pool.
    root.querySelector<HTMLButtonElement>('[data-testid="delete-pool-btn"]')!.click()
    await flush()
    expect(api.deleteRuntimePool).toHaveBeenCalledWith('im_bridges', true)

    // Save assignment & clear demotion.
    root.querySelector<HTMLButtonElement>('[data-plugin-id="idle_ded"] [data-testid="save-assignment-btn"]')!.click()
    await flush()
    expect(api.setPluginRuntimeAssignment).toHaveBeenCalledWith(
      'idle_ded',
      expect.objectContaining({ apply_now: true }),
    )

    root.querySelector<HTMLButtonElement>('[data-plugin-id="native_tool"] [data-testid="clear-demotion-btn"]')!.click()
    await flush()
    expect(api.clearPluginDemotion).toHaveBeenCalledWith('native_tool', true)

    // Switch to developer view and check advisory snippet rendering.
    root.querySelector<HTMLButtonElement>('[data-view="developer"]')!.click()
    await flush()
    expect(root.querySelector('[data-testid="runtime-developer-view"]')).not.toBeNull()
    expect(root.querySelector('[data-advisory-code="DEV_CANDIDATE_ON_DEMAND"]')?.textContent).toContain(
      'activation = "on_demand"',
    )

    // Clearing route query params resets view back to user and clears plugin filter.
    routeState.query = { view: 'developer', plugin: 'idle_ded' }
    await flush()
    routeState.query = {}
    await flush()
    expect(root.querySelector('[data-testid="runtime-user-view"]')).not.toBeNull()
  })

  it('preserves unsaved assignment drafts across background refresh and shows error/retry in DeveloperAdvisoryList', async () => {
    const root = await mountPage('en-US')
    const modeSelect = root.querySelector<HTMLSelectElement>(
      '[data-plugin-id="idle_ded"] [data-testid="assign-mode-select"]',
    )!
    modeSelect.value = 'dedicated'
    modeSelect.dispatchEvent(new Event('change'))
    await flush()

    // Dismissing an advisory triggers loadAll(false); dirty draft on idle_ded must remain intact.
    root.querySelector<HTMLButtonElement>('[data-testid="user-advisory-dismiss"]')!.click()
    await flush()
    expect(
      root.querySelector<HTMLSelectElement>('[data-plugin-id="idle_ded"] [data-testid="assign-mode-select"]')?.value,
    ).toBe('dedicated')

    // DeveloperAdvisoryList distinguishes fetch error from empty advisories.
    api.getRuntimeAdvisories.mockRejectedValueOnce(new Error('network down'))
    const errRoot = document.createElement('div')
    document.body.append(errRoot)
    const errApp = createApp({
      render: () => h(DeveloperAdvisoryList, { pluginId: 'idle_ded', compact: true }),
    })
    errApp.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': {} } }))
    installStubs(errApp)
    errApp.mount(errRoot)
    await flush()
    expect(errRoot.querySelector('[data-testid="dev-advisories-error"]')).not.toBeNull()
    errRoot.querySelector<HTMLButtonElement>('[data-testid="dev-advisories-retry"]')!.click()
    await flush()
    expect(errRoot.querySelector('[data-testid="dev-advisories-error"]')).toBeNull()
    errApp.unmount()
    errRoot.remove()
  })

  it('embeds DeveloperAdvisoryList in compact mode for /plugins/_forge', async () => {
    const root = document.createElement('div')
    document.body.append(root)
    const app = createApp({
      render: () => h(DeveloperAdvisoryList, { pluginId: 'idle_ded', compact: true }),
    })
    app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': {} } }))
    installStubs(app)
    app.mount(root)
    cleanup = () => {
      app.unmount()
      root.remove()
    }
    await flush()
    expect(api.getRuntimeAdvisories).toHaveBeenCalledWith({
      audience: 'developer',
      plugin_id: 'idle_ded',
      include_dismissed: false,
    })
    const openBtn = root.querySelector<HTMLButtonElement>('[data-testid="forge-open-runtime-panel"]')
    expect(openBtn).not.toBeNull()
    openBtn!.click()
    await flush()
    expect(api.push).toHaveBeenCalledWith({
      path: '/plugins/_runtime',
      query: { view: 'developer', plugin: 'idle_ded' },
    })
  })

  it('treats standby plugins as ready and in-use in PluginTile state helpers', () => {
    const state = pluginState({ id: 'web_search', name: 'Web Search', status: 'standby' }, (k) => k)
    expect(state).toEqual({ kind: 'standby', text: 'installed.state.standby' })
    expect(inUse({ id: 'web_search', name: 'Web Search', status: 'standby' })).toBe(true)
  })

  it('keeps identical runtime-scheduler i18n keys across all 8 locales and renders literal @lifecycle', () => {
    const reference = keyPaths(runtimeSchedulerMessages['en-US']).sort()
    expect(reference.length).toBeGreaterThan(50)
    for (const [locale, bundle] of Object.entries(runtimeSchedulerMessages)) {
      expect(keyPaths(bundle).sort(), `locale ${locale}`).toEqual(reference)
      const i18n = createI18n({
        legacy: false,
        locale,
        messages: { [locale]: { desc: bundle.advisory.rules.DEV_IDLE_WAKEUP_HINT.desc } },
      })
      const rendered = i18n.global.t('desc', { plugin_id: 'demo' })
      expect(rendered, `locale ${locale}`).toContain('@lifecycle(id="can_freeze")')
    }
  })

  it('surfaces incomplete pool drain failures and supports retrying drain after policy removal', async () => {
    const drainingOverview = sampleOverview()
    drainingOverview.pools = drainingOverview.pools.filter((p) => p.pool_id !== 'im_bridges')
    drainingOverview.processes.push({
      pid: 4099,
      pool_id: 'im_bridges',
      isolation_mode: 'shared',
      plugin_ids: ['idle_ded'],
      plugin_count: 1,
      cpu_percent: 0.1,
      memory_mb: 64,
      memory_uss_mb: 50,
      memory_percent: 0.2,
      num_threads: 4,
      pending_requests: 0,
    })
    const drainedOverview = sampleOverview()
    drainedOverview.pools = drainedOverview.pools.filter((p) => p.pool_id !== 'im_bridges')

    api.deleteRuntimePool
      .mockResolvedValueOnce({
        success: false,
        pool_id: 'im_bridges',
        pending_drain: true,
        failed_migrations: [{ plugin_id: 'idle_ded', error: 'worker busy' }],
        remaining_plugins: ['idle_ded'],
        pool_shutdown: false,
      })
      .mockResolvedValueOnce({
        success: true,
        pool_id: 'im_bridges',
        already_deleted: true,
        pending_drain: false,
        pool_shutdown: true,
      })
    api.getRuntimeOverview
      .mockResolvedValueOnce(sampleOverview())
      .mockResolvedValueOnce(drainingOverview)
      .mockResolvedValueOnce(drainedOverview)

    const root = await mountPage('en-US')
    root.querySelector<HTMLButtonElement>('[data-testid="delete-pool-btn"]')!.click()
    await flush()

    expect(uiMocks.messageWarning).toHaveBeenCalledTimes(1)
    expect(uiMocks.messageSuccess).not.toHaveBeenCalled()
    const drainRow = root.querySelector('[data-testid="draining-pool-row"][data-pool-id="im_bridges"]')
    expect(drainRow).not.toBeNull()
    expect(drainRow?.textContent).toContain('Idle Dedicated: worker busy')
    expect(drainRow?.textContent).not.toContain('[object Object]')

    root.querySelector<HTMLButtonElement>('[data-testid="retry-drain-pool-btn"]')!.click()
    await flush()

    expect(api.deleteRuntimePool).toHaveBeenNthCalledWith(2, 'im_bridges', true)
    expect(uiMocks.messageSuccess).toHaveBeenCalledTimes(1)
    expect(root.querySelector('[data-testid="draining-pool-row"]')).toBeNull()
  })

  it('requires explicit confirmation before assigning a trust-restricted plugin to a shared pool', async () => {
    const ov = sampleOverview()
    ov.plugins.push({
      plugin_id: 'local_untrusted',
      name: 'Local Untrusted',
      version: '1.0.0',
      placement: {
        plugin_id: 'local_untrusted',
        isolation_mode: 'dedicated',
        pool_id: null,
        reason_code: 'trust_blocked',
        locked: false,
        active_demotion: null,
        eligibility: {
          plugin_id: 'local_untrusted',
          plugin_version: '1.0.0',
          install_channel: 'manual',
          manifest_isolation: 'auto',
          technically_eligible: true,
          auto_shared_eligible: false,
          hard_blocked_reasons: [],
          trust_blocked_reasons: ['untrusted_install_channel'],
          findings: [],
          default_pool_id: null,
        },
      },
      eligibility: {
        plugin_id: 'local_untrusted',
        plugin_version: '1.0.0',
        install_channel: 'manual',
        manifest_isolation: 'auto',
        technically_eligible: true,
        auto_shared_eligible: false,
        hard_blocked_reasons: [],
        trust_blocked_reasons: ['untrusted_install_channel'],
        findings: [],
        default_pool_id: null,
      },
      running: true,
      running_isolation_mode: 'dedicated',
      running_pool_id: null,
      startup_ms: 120,
      user_override: null,
      watchdog_profile: null,
      lazy_activation: {
        activation_mode: 'always',
        idle_freeze_seconds: null,
        standby: false,
        standby_blocked_reasons: [],
        manually_stopped: false,
        idle_seconds: 10,
      },
    })
    // Also add a stale version demotion record that must NOT render a badge on local_untrusted.
    ov.watchdog_demotions.local_untrusted = {
      plugin_id: 'local_untrusted',
      plugin_version: '0.9.0',
      reason_code: 'crash_suspect',
    }
    api.getRuntimeOverview.mockResolvedValue(ov)

    const root = await mountPage('en-US')
    const rowEl = root.querySelector('[data-plugin-id="local_untrusted"]')!
    expect(rowEl.querySelector('[data-testid="trust-restricted-badge"]')).not.toBeNull()
    expect(rowEl.querySelector('[data-testid="demoted-badge"]')).toBeNull()

    const modeSelect = rowEl.querySelector<HTMLSelectElement>('[data-testid="assign-mode-select"]')!
    modeSelect.value = 'shared'
    modeSelect.dispatchEvent(new Event('change'))
    await flush()

    // Cancelling confirmation aborts the mutation.
    uiMocks.confirm.mockRejectedValueOnce('cancel')
    rowEl.querySelector<HTMLButtonElement>('[data-testid="save-assignment-btn"]')!.click()
    await flush()
    expect(uiMocks.confirm).toHaveBeenCalledTimes(1)
    expect(api.setPluginRuntimeAssignment).not.toHaveBeenCalled()

    // Confirming submits the shared-pool override.
    uiMocks.confirm.mockResolvedValueOnce('confirm')
    rowEl.querySelector<HTMLButtonElement>('[data-testid="save-assignment-btn"]')!.click()
    await flush()
    expect(uiMocks.confirm).toHaveBeenCalledTimes(2)
    expect(api.setPluginRuntimeAssignment).toHaveBeenCalledWith(
      'local_untrusted',
      expect.objectContaining({ target_mode: 'shared', apply_now: true }),
    )
  })

  it('clears dirty draft immediately after save even if refresh fails, and clears stale advisories on plugin switch', async () => {
    const initialOv = sampleOverview()
    const refreshedOv = sampleOverview()
    api.getRuntimeOverview
      .mockResolvedValueOnce(initialOv)
      .mockRejectedValueOnce(new Error('transient refresh failure'))
      .mockResolvedValueOnce(refreshedOv)

    const root = await mountPage('en-US')
    const modeSelect = root.querySelector<HTMLSelectElement>(
      '[data-plugin-id="idle_ded"] [data-testid="assign-mode-select"]',
    )!
    modeSelect.value = 'dedicated'
    modeSelect.dispatchEvent(new Event('change'))
    await flush()

    // Save succeeds, immediate refresh fails; dirty flag must already be cleared.
    root.querySelector<HTMLButtonElement>('[data-plugin-id="idle_ded"] [data-testid="save-assignment-btn"]')!.click()
    await flush()
    expect(api.setPluginRuntimeAssignment).toHaveBeenCalledTimes(1)

    // Subsequent manual refresh reconciles draft back to server state ('auto').
    root.querySelector<HTMLButtonElement>('[data-testid="runtime-refresh"]')!.click()
    await flush()
    expect(
      root.querySelector<HTMLSelectElement>('[data-plugin-id="idle_ded"] [data-testid="assign-mode-select"]')?.value,
    ).toBe('auto')

    // DeveloperAdvisoryList clears plugin A advisories when switching to plugin B whose fetch fails.
    const switchState = reactive({ pluginId: 'plugin_a' })
    api.getRuntimeAdvisories
      .mockResolvedValueOnce(sampleAdvisories())
      .mockRejectedValueOnce(new Error('plugin_b failed'))
    const swRoot = document.createElement('div')
    document.body.append(swRoot)
    const swApp = createApp({
      render: () => h(DeveloperAdvisoryList, { pluginId: switchState.pluginId, compact: true }),
    })
    swApp.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': {} } }))
    installStubs(swApp)
    swApp.mount(swRoot)
    await flush()
    expect(swRoot.querySelectorAll('[data-testid="dev-advisory-item"]').length).toBe(2)

    switchState.pluginId = 'plugin_b'
    await flush()
    expect(swRoot.querySelectorAll('[data-testid="dev-advisory-item"]').length).toBe(0)
    expect(swRoot.querySelector('[data-testid="dev-advisories-error"]')).not.toBeNull()
    swApp.unmount()
    swRoot.remove()
  })

  it('requires explicit confirmation for cross-tier pool overrides, isolates advisory failures, and tolerates constructor pool_id', async () => {
    const ov = sampleOverview()
    ov.pools.push({
      pool_id: 'market_shared',
      builtin: true,
      max_plugins: 16,
      watchdog_sensitivity: 'standard',
      auto_demote: true,
      description: 'Market shared pool',
      alive: true,
      pid: 4003,
      plugin_ids: [],
      plugin_count: 0,
      event_loop_lag_ms_p95: 4,
      metrics: null,
    })
    ov.plugins[0]!.eligibility!.default_pool_id = 'market_shared'
    // Orphan process whose pool_id collides with Object.prototype.constructor must render safely.
    ov.processes.push({
      pid: 4999,
      pool_id: 'constructor',
      isolation_mode: 'shared',
      plugin_ids: ['idle_ded'],
      plugin_count: 1,
      cpu_percent: 0,
      memory_mb: 32,
      memory_uss_mb: 25,
      memory_percent: 0.1,
      num_threads: 2,
      pending_requests: 0,
    })

    // Overview succeeds while advisories fail: page stays usable and shows isolated retry.
    let resolveSlowRetry!: (value: RuntimeAdvisoriesResponse) => void
    const slowRetryPromise = new Promise<RuntimeAdvisoriesResponse>((resolve) => {
      resolveSlowRetry = resolve
    })
    api.getRuntimeOverview.mockResolvedValue(ov)
    api.getRuntimeAdvisories
      .mockRejectedValueOnce(new Error('advisory scan failed'))
      .mockReturnValueOnce(slowRetryPromise)
      .mockRejectedValueOnce(new Error('refresh advisories failed'))
      .mockResolvedValueOnce(sampleAdvisories())

    const root = await mountPage('en-US')
    expect(root.querySelector('[data-testid="runtime-user-view"]')).not.toBeNull()
    expect(root.querySelector('[data-testid="draining-pool-row"][data-pool-id="constructor"]')).not.toBeNull()
    expect(root.querySelector('[data-testid="user-advisories-error"]')).not.toBeNull()

    // Start retryAdvisories, then trigger loadAll while retry is still pending:
    // loadAll taking over advSeq must still clear advisoriesLoading in its finally block.
    const retryBtn = root.querySelector<HTMLButtonElement>('[data-testid="user-advisories-retry"]')!
    retryBtn.click()
    await flush()
    expect(retryBtn.getAttribute('data-loading')).toBe('true')
    root.querySelector<HTMLButtonElement>('[data-testid="runtime-refresh"]')!.click()
    await flush()
    resolveSlowRetry(sampleAdvisories())
    await flush()
    expect(root.querySelector<HTMLButtonElement>('[data-testid="user-advisories-retry"]')?.getAttribute('data-loading')).toBe('false')

    // Retry advisories independently and recover.
    root.querySelector<HTMLButtonElement>('[data-testid="user-advisories-retry"]')!.click()
    await flush()
    expect(root.querySelector('[data-testid="user-advisories-error"]')).toBeNull()
    expect(root.querySelectorAll('[data-testid="user-advisory-item"]').length).toBe(1)

    // Selecting builtin_shared for a plugin whose default_pool_id is market_shared triggers cross-tier warning & confirm.
    const rowEl = root.querySelector('[data-plugin-id="idle_ded"]')!
    const modeSelect = rowEl.querySelector<HTMLSelectElement>('[data-testid="assign-mode-select"]')!
    modeSelect.value = 'shared'
    modeSelect.dispatchEvent(new Event('change'))
    await flush()
    const poolSelect = rowEl.querySelector<HTMLSelectElement>('[data-testid="assign-pool-select"]')!
    poolSelect.value = 'builtin_shared'
    poolSelect.dispatchEvent(new Event('change'))
    await flush()
    expect(rowEl.querySelector('[data-testid="cross-tier-pool-badge"]')).not.toBeNull()

    uiMocks.confirm.mockRejectedValueOnce('cancel')
    rowEl.querySelector<HTMLButtonElement>('[data-testid="save-assignment-btn"]')!.click()
    await flush()
    expect(uiMocks.confirm).toHaveBeenCalledTimes(1)
    expect(api.setPluginRuntimeAssignment).not.toHaveBeenCalled()

    uiMocks.confirm.mockResolvedValueOnce('confirm')
    rowEl.querySelector<HTMLButtonElement>('[data-testid="save-assignment-btn"]')!.click()
    await flush()
    expect(uiMocks.confirm).toHaveBeenCalledTimes(2)
    expect(api.setPluginRuntimeAssignment).toHaveBeenCalledWith(
      'idle_ded',
      expect.objectContaining({ target_mode: 'shared', pool_id: 'builtin_shared' }),
    )

    // Developer view disables dismiss button while its own advisory is busy (unwrapped busyAdvisoryId).
    root.querySelector<HTMLButtonElement>('[data-view="developer"]')!.click()
    await flush()
    let releaseDismiss!: () => void
    api.dismissRuntimeAdvisory.mockImplementationOnce(
      () => new Promise((resolve) => { releaseDismiss = () => resolve({ success: true }) }),
    )
    const devDismissBtn = root.querySelector<HTMLButtonElement>('[data-testid="dev-advisory-dismiss"]')!
    devDismissBtn.click()
    await flush()
    expect(devDismissBtn.disabled).toBe(true)
    releaseDismiss()
    await flush()
  })
})
